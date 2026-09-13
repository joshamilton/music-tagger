################################################################################
### test_cue_log.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for the shared CUE/LOG rename engine.
################################################################################

################################################################################
### Import packages
################################################################################

import os

from src.cue_log import apply_cue_log, plan_cue_log

################################################################################
### Builders
################################################################################

def _album(tmp_path, layout):
    """
    layout: {relative_dir: [filenames]}. '' is the album folder itself.
    Creates the dirs and empty files under tmp_path/'Album'. Returns the
    album path.
    """
    album = tmp_path / "Album"
    for rel, names in layout.items():
        folder = album / rel if rel else album
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_text("x")
    return str(album)

################################################################################
### plan_cue_log
################################################################################

def test_album_folder_cue_and_log(tmp_path):
    album = _album(tmp_path, {"": ["CDImage.cue", "ripper.log"]})
    result = plan_cue_log(album, "Kind of Blue", {})
    assert (album, "CDImage.cue", "Kind of Blue.cue") in result.renames
    assert (album, "ripper.log", "Kind of Blue.log") in result.renames
    assert result.flags == []


def test_disc_folder_cue_gets_the_disc_label(tmp_path):
    album = _album(tmp_path, {"Disc 01": ["CDImage.cue"], "Disc 02": ["CDImage.cue"]})
    result = plan_cue_log(album, "Live", {"Disc 01": "Disc 1", "Disc 02": "Disc 2"})
    by_dir = {directory: new for directory, _old, new in result.renames}
    assert by_dir[os.path.join(album, "Disc 01")] == "Live - Disc 1.cue"
    assert by_dir[os.path.join(album, "Disc 02")] == "Live - Disc 2.cue"


def test_colon_in_title_is_mapped(tmp_path):
    album = _album(tmp_path, {"": ["x.cue"]})
    result = plan_cue_log(album, "Vol 2: The Sessions", {})
    assert result.renames == [(album, "x.cue", "Vol 2 - The Sessions.cue")]


def test_already_correct_file_is_not_a_rename(tmp_path):
    album = _album(tmp_path, {"": ["Kind of Blue.cue"]})
    result = plan_cue_log(album, "Kind of Blue", {})
    assert result.renames == []
    assert (album, "Kind of Blue.cue", "Kind of Blue.cue") in result.already_correct


def test_multiple_cue_in_one_folder_is_flagged_never_renamed(tmp_path):
    album = _album(tmp_path, {"": ["FLAC - Image.cue", "WAV - Image.cue", "ripper.log"]})
    result = plan_cue_log(album, "A", {})
    cue_flags = [f for f in result.flags if f[1].endswith(".cue")]
    assert len(cue_flags) == 2
    assert all("multiple .cue" in reason for _d, _n, reason in cue_flags)
    assert not any(old.endswith(".cue") for _d, old, _new in result.renames)
    # the lone .log is still renamed
    assert (album, "ripper.log", "A.log") in result.renames


def test_flag_reasons_groups_files_under_one_reason(tmp_path):
    album = _album(tmp_path, {"": ["b.cue", "a.cue", "one.log", "two.log"]})
    result = plan_cue_log(album, "A", {}, flag_unresolved_title=False)

    # raw flags stay one-per-file, for the classical per-file CSV rows
    assert len(result.flags) == 4
    # the property joins them: reason first, then the sorted file names
    assert sorted(result.flag_reasons) == [
        "multiple .cue files in one folder -- rename by hand: a.cue, b.cue",
        "multiple .log files in one folder -- rename by hand: one.log, two.log",
    ]


def test_unresolved_title_flags_when_asked(tmp_path):
    album = _album(tmp_path, {"": ["x.cue", "y.log"]})
    result = plan_cue_log(album, None, {}, unresolved_reason="conflicting Album titles",
                          flag_unresolved_title=True)
    assert {name for _d, name, _r in result.flags} == {"x.cue", "y.log"}
    assert all("conflicting" in r for _d, _n, r in result.flags)
    assert result.renames == []


def test_unresolved_title_silent_when_not_asked_but_multi_still_flags(tmp_path):
    album = _album(tmp_path, {"": ["a.cue", "b.cue", "lone.log"]})
    result = plan_cue_log(album, None, {}, flag_unresolved_title=False)
    # the two .cue still flag; the lone .log does not (title unresolved, silent)
    assert {name for _d, name, _r in result.flags} == {"a.cue", "b.cue"}
    assert result.renames == []

################################################################################
### apply_cue_log
################################################################################

def test_apply_renames_files(tmp_path):
    album = _album(tmp_path, {"": ["CDImage.cue"], "Disc 1": ["CDImage.cue"]})
    result = plan_cue_log(album, "Live", {"Disc 1": "Disc 1"})
    errors = apply_cue_log(result.renames)
    assert errors == []
    assert os.path.isfile(os.path.join(album, "Live.cue"))
    assert os.path.isfile(os.path.join(album, "Disc 1", "Live - Disc 1.cue"))


def test_apply_reports_collision_without_overwriting(tmp_path):
    album = _album(tmp_path, {"": ["CDImage.cue", "Live.cue"]})
    errors = apply_cue_log([(album, "CDImage.cue", "Live.cue")])
    assert any("already exists" in e for e in errors)
    assert os.path.isfile(os.path.join(album, "CDImage.cue"))
