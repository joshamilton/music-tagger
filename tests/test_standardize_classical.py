################################################################################
### test_standardize_classical.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for the classical standardize implementation: every report
### row is one album (path is always the album folder); disc/track and
### CUE/LOG problems fold into that album's flag_reason instead of their
### own rows.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import os
import unicodedata
from argparse import Namespace

import pytest

from src.standardize_classical import (
    CLASSICAL_FIELDNAMES,
    CLASSICAL_RETAG_KINDS,
    CLASSICAL_TRIM_KEYS,
    LiveResult,
    analyze_one_album,
    apply_one_album,
    apply_plan_live,
    build_performance_info,
    build_plan_from_dir,
    collect_track_tags,
    format_conductor,
    format_soloists,
    join_observed,
    most_common_or_tie,
    normalize_name_list_field,
    read_report_file_list,
    resolve_album_list,
    resolve_album_title,
    run_apply,
    run_dry_run,
    run_live,
    write_report_csv,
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
    base = {'year': None, 'album': None, 'orchestra': None, 'conductor': None, 'soloists': None}
    base.update(kwargs)
    return base


class FakeAudio:
    """Minimal mutagen FLAC stand-in: dict .tags, list-wrapping setitem."""

    def __init__(self, tags):
        self.tags = dict(tags)
        self.saved = 0

    def __setitem__(self, key, value):
        for existing in [k for k in self.tags if k.lower() == key.lower() and k != key]:
            del self.tags[existing]
        self.tags[key] = value if isinstance(value, list) else [value]

    def __delitem__(self, key):
        for existing in [k for k in self.tags if k.lower() == key.lower()]:
            del self.tags[existing]

    def save(self):
        self.saved += 1


def _clean_track(parent, name, **overrides):
    """A single-track, single-disc "album" folder with clean, complete tags."""
    parent.mkdir(parents=True, exist_ok=True)
    track = parent / name
    track.write_text("dummy")
    values = {
        'Year Recorded': ['1960'], 'Album': ['Organ Works'], 'Orchestra': [''],
        'Conductor': [''], 'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['1'],
    }
    values.update(overrides)
    return str(track), FakeAudio(values)

################################################################################
### Name formatting
################################################################################

def test_format_soloists_flip_sort_join():
    assert format_soloists("Stern, Isaac; Ax, Emmanual") == "Emmanual Ax and Isaac Stern"


def test_format_soloists_one_and_two():
    assert format_soloists("Stern, Isaac") == "Isaac Stern"
    assert format_soloists(None) is None


def test_format_conductor_flip():
    assert format_conductor("Karajan, Herbert von") == "Herbert von Karajan"


def test_build_performance_info_templates():
    assert build_performance_info("BPO", None, None) == ("BPO", None)
    assert build_performance_info("BPO", "Karajan", None) == ("BPO with Karajan", None)
    assert build_performance_info("BPO", "Karajan", "Stern") == ("BPO with Karajan and Stern", None)


def test_build_performance_info_flag_cases():
    assert build_performance_info(None, None, None) == (None, "no Orchestra/Conductor/Soloists tags")
    assert build_performance_info(None, "Karajan", None) == (None, "Conductor only without Orchestra")


def test_resolve_album_title():
    assert resolve_album_title([tags(album="A"), tags(album="A")]) == ("A", None)
    title, reason = resolve_album_title([tags(album="A"), tags(album="B")])
    assert title is None and "conflicting" in reason
    title, reason = resolve_album_title([tags(), tags()])
    assert title is None and reason == "missing Album"


def test_most_common_or_tie():
    assert most_common_or_tie(["A", "A", "B"]) == ("A", False)
    assert most_common_or_tie(["A", "B"]) == ("A", True)
    assert most_common_or_tie([]) == (None, False)


def test_join_observed_sorts_and_dedupes():
    assert join_observed(["B", "A", "A", ""]) == "A|B"

################################################################################
### analyze_one_album
################################################################################

def test_analyze_one_album_planned(tmp_path, mocker):
    album = tmp_path / "Organ Works"
    track, audio = _clean_track(album, "01 - Track.flac")
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    row = analyze_one_album(str(album))

    assert row['status'] == 'planned'
    assert row['type'] == 'album'
    assert row['path'] == str(album)
    assert row['new_path'] == str(tmp_path / "[1960] Organ Works (Marie-Claire Alain)")
    assert row['new_soloist'] == 'Marie-Claire Alain'


def test_analyze_one_album_skipped_when_already_named(tmp_path, mocker):
    album = tmp_path / "[1960] Organ Works (Marie-Claire Alain)"
    track, audio = _clean_track(album, "01 - Track.flac")
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    row = analyze_one_album(str(album))
    assert row['status'] == 'skipped'


def test_analyze_one_album_flags_missing_year(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(album, "01 - Track.flac", **{'Year Recorded': ['']})
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    row = analyze_one_album(str(album))
    assert row['status'] == 'flagged'
    assert 'missing Year Recorded' in row['flag_reason']


def test_analyze_one_album_flags_whitespace_defect(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(album, "01 - Track.flac", **{'Album': [' Organ Works']})
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    row = analyze_one_album(str(album))
    assert row['status'] == 'flagged'
    assert 'whitespace' in row['flag_reason']


def test_analyze_one_album_folds_disc_track_reason_no_separate_row(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    t1 = album / "1 - A.flac"
    t1.write_text("dummy")
    t3 = album / "3 - C.flac"  # gap: track 2 missing
    t3.write_text("dummy")
    audios = {
        str(t1): FakeAudio({'Year Recorded': ['1960'], 'Album': ['X'], 'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['1']}),
        str(t3): FakeAudio({'Year Recorded': ['1960'], 'Album': ['X'], 'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['3']}),
    }
    mocker.patch('src.standardize_classical.FLAC', side_effect=lambda p: audios[p])

    row = analyze_one_album(str(album))
    assert row['status'] == 'flagged'
    assert row['type'] == 'album'  # never 'disc' -- folded into this one row
    assert 'TRACKNUMBER sequence' in row['flag_reason']


def test_analyze_one_album_folds_multiple_cue_reason(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(album, "01 - Track.flac")
    (album / "a.cue").write_text("x")
    (album / "b.cue").write_text("x")
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    row = analyze_one_album(str(album))
    assert row['status'] == 'flagged'
    assert 'multiple .cue' in row['flag_reason']


def test_analyze_one_album_no_tags_at_all(tmp_path):
    album = tmp_path / "Empty"
    album.mkdir()
    row = analyze_one_album(str(album))
    assert row['status'] == 'flagged'
    assert 'no readable FLAC tags' in row['flag_reason']

################################################################################
### apply_one_album
################################################################################

def test_apply_one_album_pads_and_renames_track_file(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir(parents=True, exist_ok=True)
    audios_by_number = {}
    for n in range(1, 13):  # width 2
        path = album / f"{n} - T{n}.flac"
        path.write_text("dummy")
        audios_by_number[n] = FakeAudio({
            'Year Recorded': ['1960'], 'Album': ['X'], 'Soloists': ['Alain, Marie-Claire'],
            'TrackNumber': [str(n)],
        })

    def fake_flac(path):
        # A track file gets renamed mid-function (padded prefix); look it
        # up by its leading number, which survives the rename, not by its
        # exact (possibly stale) path.
        number = int(os.path.basename(path).split(' - ', 1)[0])
        return audios_by_number[number]

    mocker.patch('src.standardize_classical.FLAC', side_effect=fake_flac)

    errors, review_rows, track_tags = apply_one_album(str(album))

    assert errors == []
    # the album folder itself is also renamed once everything settles --
    # track files rename in place first, then the whole folder moves.
    new_album = tmp_path / "[1960] X (Marie-Claire Alain)"
    assert new_album.is_dir()
    assert (new_album / "01 - T1.flac").is_file()
    assert (new_album / "12 - T12.flac").is_file()
    assert audios_by_number[1].tags['TrackNumber'] == ['01']
    assert review_rows == []


def test_apply_one_album_trims_whitespace_on_any_tag(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(album, "01 - Track.flac", **{'Composer': [' Bach '], 'Album': ['Organ Works']})
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    apply_one_album(str(album))

    assert audio.tags['Composer'] == ['Bach']


def test_apply_one_album_normalizes_soloists_and_saves_once(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(
        album, "01 - Track.flac", **{'Soloists': ['Isaac Stern; Ax, Emmanual'], 'Album': ['Recital']},
    )
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    apply_one_album(str(album))

    assert audio.tags['Soloists'] == ['Ax, Emmanual; Stern, Isaac']
    assert audio.saved == 1


def test_apply_one_album_normalizes_composer_and_saves_once(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(
        album, "01 - Track.flac",
        **{'Composer': ['Strauss, Johann II;Strauss, Josef'], 'Album': ['Waltzes and Polkas']},
    )
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    apply_one_album(str(album))

    assert audio.tags['Composer'] == ['Strauss, Johann II; Strauss, Josef']
    assert audio.saved == 1


def test_apply_one_album_collapses_a_raw_multivalue_composer_tag(tmp_path, mocker):
    # Two native Composer comments (never through a standardize live pass
    # before) -- collapsed to one joined comment and normalized, all in
    # the same open/save pass.
    album = tmp_path / "Album"
    track, audio = _clean_track(
        album, "01 - Track.flac",
        **{'Composer': ['Strauss, Johann II', 'Josef Strauss'], 'Album': ['Waltzes and Polkas']},
    )
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    apply_one_album(str(album))

    assert audio.tags['Composer'] == ['Strauss, Johann II; Strauss, Josef']
    assert audio.saved == 1


def test_apply_one_album_renames_cue_log_and_disc_folder(tmp_path, mocker):
    # Two discs so the album is not disc/track-blocked (a lone disc folder
    # always blocks) -- disc-folder rename, CUE rename, and the final
    # album-folder rename all get to happen in the same pass.
    album = tmp_path / "Album"
    album.mkdir()
    d1 = make_disc_with_flac(album, "CD 1")
    d2 = make_disc_with_flac(album, "CD 2")
    (d1 / "CDImage.cue").write_text("x")
    (d2 / "CDImage.cue").write_text("x")
    audios_by_disc = {
        '1': FakeAudio({
            'Year Recorded': ['1996'], 'Album': ['French String Quartets'],
            'Soloists': ['Auryn Quartet'], 'TrackNumber': ['1'], 'DiscNumber': ['1'],
        }),
        '2': FakeAudio({
            'Year Recorded': ['1996'], 'Album': ['French String Quartets'],
            'Soloists': ['Auryn Quartet'], 'TrackNumber': ['1'], 'DiscNumber': ['2'],
        }),
    }

    def fake_flac(path):
        # The disc folder gets renamed ("CD N" -> "Disc N") mid-function;
        # look up by the digits in its folder name, which survive the
        # rename, not by the folder's exact (possibly stale) name.
        folder = os.path.basename(os.path.dirname(path))
        disc_num = ''.join(ch for ch in folder if ch.isdigit())
        return audios_by_disc[disc_num]

    mocker.patch('src.standardize_classical.FLAC', side_effect=fake_flac)

    errors, review_rows, _ = apply_one_album(str(album))

    assert errors == []
    new_album = tmp_path / "[1996] French String Quartets (Auryn Quartet)"
    assert new_album.is_dir()
    assert (new_album / "Disc 1").is_dir()
    assert (new_album / "Disc 2").is_dir()
    assert (new_album / "Disc 1" / "French String Quartets - Disc 1.cue").is_file()
    assert (new_album / "Disc 2" / "French String Quartets - Disc 2.cue").is_file()
    assert review_rows == []


def test_apply_one_album_deletes_empty_non_disc_subfolder(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(album, "01 - Track.flac")
    art = album / "Artwork"
    art.mkdir()
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    apply_one_album(str(album))

    assert not art.exists()


def test_apply_one_album_blocked_still_pads_but_leaves_disc_number(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    t1 = album / "1 - A.flac"
    t1.write_text("dummy")
    t3 = album / "3 - C.flac"
    t3.write_text("dummy")
    audios = {
        str(t1): FakeAudio({'Year Recorded': ['1960'], 'Album': ['X'], 'Soloists': [''], 'TrackNumber': ['1']}),
        str(t3): FakeAudio({'Year Recorded': ['1960'], 'Album': ['X'], 'Soloists': [''], 'TrackNumber': ['3']}),
    }
    mocker.patch('src.standardize_classical.FLAC', side_effect=lambda p: audios[p])

    errors, review_rows, _ = apply_one_album(str(album))

    assert errors == []
    assert len(review_rows) == 1
    assert review_rows[0]['status'] == 'flagged'
    assert not (tmp_path / "[1960] X").exists()  # album folder not renamed while flagged

################################################################################
### build_plan_from_dir / run_dry_run
################################################################################

def test_build_plan_from_dir_reports_uniques(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(album, "01 - Track.flac")
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    rows, uniques = build_plan_from_dir([str(album)])

    assert len(rows) == 1
    assert uniques['album'] == {'Organ Works'}
    assert uniques['soloist'] == {'Alain, Marie-Claire'}


def test_run_dry_run_writes_schema_and_skips_nothing_but_skipped(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "[1960] Organ Works (Marie-Claire Alain)"  # already correctly named
    track, audio = _clean_track(album, "01 - Track.flac")
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    out = tmp_path / "report.csv"
    run_dry_run(Namespace(dir=str(root), output_file=str(out)))

    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0].keys()) if rows else CLASSICAL_FIELDNAMES
    assert rows == []  # the one album is 'skipped' -- filtered from the report
    assert (tmp_path / "report_albums.csv").is_file()
    assert (tmp_path / "report_soloists.csv").is_file()
    assert (tmp_path / "report_composers.csv").is_file()
    assert (tmp_path / "report_arrangers.csv").is_file()
    assert (tmp_path / "report_genres.csv").is_file()


def test_run_dry_run_requires_output_file(tmp_path):
    with pytest.raises(ValueError, match="--output-file is required"):
        run_dry_run(Namespace(dir=str(tmp_path), output_file=None))

################################################################################
### apply_plan_live / run_live
################################################################################

def test_apply_plan_live_returns_liveresult(tmp_path, mocker):
    album = tmp_path / "Album"
    track, audio = _clean_track(album, "01 - Track.flac")
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    result = apply_plan_live([str(album)])

    assert isinstance(result, LiveResult)
    assert result.errors == []
    assert result.review_rows == []
    new_album = tmp_path / "[1960] Organ Works (Marie-Claire Alain)"
    assert new_album.is_dir()


def test_run_live_writes_review_csv_and_companions(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Album"
    track, audio = _clean_track(album, "01 - Track.flac", **{'Year Recorded': ['']})  # will stay flagged
    mocker.patch('src.standardize_classical.FLAC', return_value=audio)

    out = tmp_path / "review.csv"
    run_live(Namespace(dir=str(root), output_file=str(out)))

    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]['status'] == 'flagged'
    assert (tmp_path / "review_albums.csv").is_file()


def test_run_live_requires_output_file(tmp_path):
    with pytest.raises(ValueError, match="--output-file is required"):
        run_live(Namespace(dir=str(tmp_path), output_file=None))

################################################################################
### run_apply (main report)
################################################################################

def test_run_apply_moves_planned_album_to_new_path(tmp_path):
    root = tmp_path / "lib"
    album = root / "Old Name"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    new_path = root / "[1960] New Name (Marie-Claire Alain)"

    plan = tmp_path / "plan.csv"
    row = {key: '' for key in CLASSICAL_FIELDNAMES}
    row.update({'path': str(album), 'type': 'album', 'status': 'planned', 'new_path': str(new_path)})
    with open(plan, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=CLASSICAL_FIELDNAMES)
        writer.writeheader()
        writer.writerow(row)

    run_apply(Namespace(file_list=str(plan), dir=None, output_file=None))

    assert new_path.is_dir()
    assert not album.exists()


def test_run_apply_skips_flagged_rows(tmp_path):
    root = tmp_path / "lib"
    album = root / "Old Name"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")

    plan = tmp_path / "plan.csv"
    row = {key: '' for key in CLASSICAL_FIELDNAMES}
    row.update({
        'path': str(album), 'type': 'album', 'status': 'flagged',
        'new_path': str(root / "Nope"), 'flag_reason': 'test',
    })
    with open(plan, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=CLASSICAL_FIELDNAMES)
        writer.writeheader()
        writer.writerow(row)

    run_apply(Namespace(file_list=str(plan), dir=None, output_file=None))

    assert album.is_dir()
    assert not (root / "Nope").exists()


def test_run_apply_retag_requires_dir(tmp_path):
    map_csv = tmp_path / "report_conductors.csv"
    with open(map_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_conductor', 'new_conductor'])
        writer.writerow(['Old', 'New'])

    with pytest.raises(ValueError, match='requires --dir'):
        run_apply(Namespace(file_list=str(map_csv), dir=None, output_file=None))


def test_run_apply_retag_renames_touched_album_only(tmp_path, mocker):
    root = tmp_path / "lib"
    touched = root / "Old Album"
    touched.mkdir(parents=True)
    touched_track = touched / "01 - Track.flac"
    touched_track.write_text("dummy")

    untouched = root / "Untouched Album"
    untouched.mkdir(parents=True)
    untouched_track = untouched / "01 - Track.flac"
    untouched_track.write_text("dummy")

    audios = {
        str(touched_track): FakeAudio({
            'Year Recorded': ['1960'], 'Album': ['Old Album'],
            'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['1'],
        }),
        str(untouched_track): FakeAudio({
            'Year Recorded': ['1960'], 'Album': ['Some Other Album'],
            'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['1'],
        }),
    }
    # retag.py is imported bare (`import retag`) from standardize_classical.py,
    # so the module object to patch is the bare one, not src.retag.
    mocker.patch('retag.FLAC', side_effect=lambda p: audios[p])
    mocker.patch('src.standardize_classical.FLAC', side_effect=lambda p: audios[p])

    map_csv = tmp_path / "report_albums.csv"
    with open(map_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_album', 'new_album'])
        writer.writerow(['Old Album', 'New Album'])

    run_apply(Namespace(dir=str(root), file_list=str(map_csv), output_file=str(tmp_path / "review.csv")))

    assert not touched.exists()
    assert (root / "[1960] New Album (Marie-Claire Alain)").is_dir()
    assert untouched.is_dir()

################################################################################
### resolve_album_list (--scope-file / --album-list)
################################################################################

def test_resolve_album_list_scope_file(tmp_path):
    album = tmp_path / "lib" / "Album"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")

    scope_csv = tmp_path / "prior_report.csv"
    with open(scope_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=CLASSICAL_FIELDNAMES)
        writer.writeheader()
        row = {key: '' for key in CLASSICAL_FIELDNAMES}
        row.update({'path': str(album), 'type': 'album', 'status': 'flagged'})
        writer.writerow(row)

    albums = resolve_album_list(Namespace(dir=str(tmp_path / "lib"), scope_file=str(scope_csv),
                                           album_list=None, album_list_out=None))
    assert albums == [str(album)]


def test_resolve_album_list_falls_back_to_discovery(tmp_path):
    root = tmp_path / "lib"
    album = root / "Album"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")

    albums = resolve_album_list(Namespace(dir=str(root), scope_file=None, album_list=None, album_list_out=None))
    assert albums == [str(album)]

################################################################################
### CLASSICAL_RETAG_KINDS registration
################################################################################

def test_classical_retag_kinds_soloist_uses_normalize_name_list_field():
    soloist_kind = next(k for k in CLASSICAL_RETAG_KINDS if k.key == 'soloist')
    assert soloist_kind.groups[0].split_semicolon is True
    assert soloist_kind.normalize is normalize_name_list_field


def test_classical_retag_kinds_composer_uses_normalize_name_list_field():
    composer_kind = next(k for k in CLASSICAL_RETAG_KINDS if k.key == 'composer')
    assert composer_kind.groups[0].split_semicolon is True
    assert composer_kind.normalize is normalize_name_list_field


def test_classical_retag_kinds_cover_album_orchestra_conductor_soloist_composer_arranger_genre():
    assert {k.key for k in CLASSICAL_RETAG_KINDS} == {
        'album', 'orchestra', 'conductor', 'soloist', 'composer', 'arranger', 'genre',
    }
