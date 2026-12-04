################################################################################
### test_disc_track.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for the shared DISCNUMBER / TRACKNUMBER rule engine.
################################################################################

################################################################################
### Import packages
################################################################################

from src.disc_track import (
    DiscTrackInput,
    DiscTrackPlan,
    DiscTrackTrack,
    analyze_disc_track,
    apply_disc_folder_renames,
    apply_subfolder_deletions,
    disc_pad_width,
    rename_track_file,
    stage_disc_number,
    stage_track_number,
    strict_disc_name,
)

################################################################################
### Builders
################################################################################

def _track(disc_folder, discnumber, tracknumber, name):
    return DiscTrackTrack(
        full_path=f"/lib/Album/{disc_folder + '/' if disc_folder else ''}{name}",
        disc_folder=disc_folder,
        discnumber_raw=discnumber or None,
        tracknumber_raw=tracknumber or None,
        file_basename=name,
    )


def _single_disc(count, *, discnumber=''):
    """One disc, tracks directly in the album folder, 1..count, padded to
    the album's widest track number. No subfolders."""
    pad = len(str(count))
    return DiscTrackInput(
        album_path="/lib/Album",
        subfolders={},
        tracks=[
            _track(None, discnumber, str(n).zfill(pad), f"{str(n).zfill(pad)} - Track.flac")
            for n in range(1, count + 1)
        ],
    )


def _multi_disc(disc_counts, *, folder_names=None, disc_tags=None, extra_subfolders=None):
    """
    disc_counts: list of track counts per disc, disc 1 first.
    folder_names / disc_tags: override the "Disc NN" folder name / the
    DISCNUMBER tag written on that disc's tracks.
    extra_subfolders: {name: holds_keep_file} merged into subfolders.

    Track numbers restart at 1 per disc and are padded to the album's
    widest track number (across all discs), matching the real rule.
    """
    n_discs = len(disc_counts)
    width = len(str(n_discs))
    pad = len(str(max(disc_counts)))
    folder_names = folder_names or [strict_disc_name(i, width) for i in range(1, n_discs + 1)]
    disc_tags = disc_tags or [str(i).zfill(width) for i in range(1, n_discs + 1)]
    tracks = []
    for folder, tag, count in zip(folder_names, disc_tags, disc_counts):
        for n in range(1, count + 1):
            tracks.append(_track(folder, tag, str(n).zfill(pad), f"{str(n).zfill(pad)} - Track.flac"))
    subfolders = {name: True for name in folder_names}
    subfolders.update(extra_subfolders or {})
    return DiscTrackInput(
        album_path="/lib/Album",
        subfolders=subfolders,
        tracks=tracks,
    )

################################################################################
### Helpers
################################################################################

def test_disc_pad_width():
    assert disc_pad_width([]) == 1
    assert disc_pad_width([1, 2]) == 1
    assert disc_pad_width([1, 10]) == 2


def test_strict_disc_name():
    assert strict_disc_name(1, 1) == "Disc 1"
    assert strict_disc_name(3, 2) == "Disc 03"

################################################################################
### Clean albums
################################################################################

def test_single_disc_clean_has_no_reasons():
    result = analyze_disc_track(_single_disc(10))
    assert result.flag_reasons == []
    assert result.plan.blocked is False


def test_multi_disc_clean_has_no_reasons():
    result = analyze_disc_track(_multi_disc([12, 10]))
    assert result.flag_reasons == []
    assert result.plan.blocked is False

################################################################################
### DISCNUMBER on a single-disc album
################################################################################

def test_single_disc_stray_discnumber_is_planned_none():
    data = _single_disc(5, discnumber='1')
    result = analyze_disc_track(data)
    assert any("single-disc album" in r for r in result.flag_reasons)
    assert all(
        result.plan.tag_targets[t.full_path]['discnumber'] is None
        for t in data.tracks
    )
    assert result.plan.blocked is False


def test_single_disc_discnumber_two_is_mis_organized_and_blocks():
    data = _single_disc(6)
    for track in data.tracks[:3]:
        track.discnumber_raw = '1'
    for track in data.tracks[3:]:
        track.discnumber_raw = '2'
    result = analyze_disc_track(data)
    assert any("mis-organized multi-disc set" in r for r in result.flag_reasons)
    assert not any("remove it" in r for r in result.flag_reasons)
    assert result.plan.tag_targets == {}
    assert result.plan.blocked is True


def test_single_disc_discnumber_all_one_but_duplicate_tracks_is_mis_organized():
    data = DiscTrackInput(
        album_path="/lib/Album",
        subfolders={},
        tracks=(
            [_track(None, '1', str(n).zfill(2), f"{n} - A.flac") for n in range(1, 4)]
            + [_track(None, '1', str(n).zfill(2), f"{n} - B.flac") for n in range(1, 4)]
        ),
    )
    result = analyze_disc_track(data)
    assert any("mis-organized multi-disc set" in r for r in result.flag_reasons)
    assert result.plan.blocked is True

################################################################################
### Disc folders
################################################################################

def test_wrong_disc_folder_padding_is_a_safe_rename():
    data = _multi_disc([5, 5], folder_names=["Disc 01", "Disc 02"])
    # 2-disc album -> width 1 -> expected "Disc 1" / "Disc 2"
    result = analyze_disc_track(data)
    assert ("Disc 01", "Disc 1") in result.plan.disc_folder_renames
    assert result.plan.blocked is False


def test_cd_prefixed_folder_is_a_safe_rename():
    data = _multi_disc([5, 5], folder_names=["CD1", "CD2"])
    result = analyze_disc_track(data)
    assert ("CD1", "Disc 1") in result.plan.disc_folder_renames
    assert result.plan.blocked is False


def test_disc_folder_subtitle_is_stripped_not_blocked():
    data = _multi_disc([5, 5], folder_names=["Disc 1 - Studio", "Disc 2 - Live"])
    result = analyze_disc_track(data)
    assert ("Disc 1 - Studio", "Disc 1") in result.plan.disc_folder_renames
    assert ("Disc 1 - Studio", "- Studio") in result.plan.removed_disc_text
    assert result.plan.blocked is False


def test_disc_folder_parenthetical_annotation_is_stripped():
    data = _multi_disc([5, 5], folder_names=["Disc 1 (Bad Rip)", "Disc 2"])
    result = analyze_disc_track(data)
    assert ("Disc 1 (Bad Rip)", "Disc 1") in result.plan.disc_folder_renames
    assert result.plan.blocked is False


def test_disc_folder_trailing_number_is_manual_and_blocks():
    # "Disc 1 - 2" could be a combined disc -- don't auto-strip
    data = _multi_disc([5, 5], folder_names=["Disc 1 - 2", "Disc 3"], disc_tags=["1", "3"])
    result = analyze_disc_track(data)
    assert any("may name another disc" in r for r in result.flag_reasons)
    assert "Disc 1 - 2" in result.plan.manual_subfolders
    assert result.plan.blocked is True


def test_disc_folder_trailing_disc_word_is_manual():
    data = _multi_disc([5, 5], folder_names=["Disc 1 Disc 2", "Disc 3"], disc_tags=["1", "3"])
    result = analyze_disc_track(data)
    assert "Disc 1 Disc 2" in result.plan.manual_subfolders
    assert result.plan.blocked is True


def test_disc_folder_trailing_year_range_is_stripped_not_blocked():
    # "1921-1923" starts with a digit like a combined-disc number would,
    # but it's a year range, not a plausible disc count -- strip it.
    data = _multi_disc([5, 5], folder_names=["Disc 01 - 1921-1923", "Disc 02"])
    result = analyze_disc_track(data)
    assert ("Disc 01 - 1921-1923", "Disc 1") in result.plan.disc_folder_renames
    assert ("Disc 01 - 1921-1923", "- 1921-1923") in result.plan.removed_disc_text
    assert result.plan.blocked is False


def test_disc_folder_trailing_year_is_stripped_not_blocked():
    data = _multi_disc([5, 5], folder_names=["Disc 1 - 1996 Remaster", "Disc 2"])
    result = analyze_disc_track(data)
    assert ("Disc 1 - 1996 Remaster", "Disc 1") in result.plan.disc_folder_renames
    assert result.plan.blocked is False


def test_disc_folder_trailing_two_digit_number_is_still_manual():
    # a plausible disc count (<= 2 digits) with nothing else after it is
    # still read as a genuine combined disc, e.g. a 12-disc box set.
    data = _multi_disc([5, 5], folder_names=["Disc 1 - 12", "Disc 3"], disc_tags=["1", "3"])
    result = analyze_disc_track(data)
    assert "Disc 1 - 12" in result.plan.manual_subfolders
    assert result.plan.blocked is True


def test_non_disc_subfolder_without_keep_files_is_deleted():
    data = _multi_disc([5, 5], extra_subfolders={"Artwork": False})
    result = analyze_disc_track(data)
    assert "Artwork" in result.plan.subfolder_deletions
    assert "Artwork" not in result.plan.manual_subfolders
    assert result.plan.blocked is False


def test_non_disc_subfolder_with_keep_files_blocks():
    data = _multi_disc([5, 5], extra_subfolders={"Bonus": True})
    result = analyze_disc_track(data)
    assert "Bonus" in result.plan.manual_subfolders
    assert "Bonus" not in result.plan.subfolder_deletions
    assert result.plan.blocked is True


def test_single_disc_folder_is_flagged():
    data = _multi_disc([5], folder_names=["Disc 1"], disc_tags=["1"])
    result = analyze_disc_track(data)
    assert any("single disc folder" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_gap_between_discs_that_hold_audio_is_renumbered_not_blocked():
    data = _multi_disc([5, 5], folder_names=["Disc 1", "Disc 3"], disc_tags=["1", "3"])
    result = analyze_disc_track(data)
    assert any("not contiguous" in r and "renumbered" in r for r in result.flag_reasons)
    assert result.plan.blocked is False
    assert result.plan.renumber_renames == [("Disc 3", "Disc 2")]
    assert result.plan.folder_renames_to_apply() == [("Disc 3", "Disc 2")]
    assert result.disc_labels == {"Disc 1": "Disc 1", "Disc 3": "Disc 2"}
    # Only the tracks of the renumbered disc get a new DISCNUMBER.
    changed = {path: target['discnumber'] for path, target in result.plan.tag_targets.items()}
    assert set(changed.values()) == {"2"}
    assert all("/Disc 3/" in path for path in changed)
    assert len(changed) == 5


def test_empty_disc_folders_are_deleted_and_the_discs_renumbered():
    # Folders 1..4; audio in 1 and 4 only (a folder with nothing to keep reads False).
    data = _multi_disc(
        [3, 3], folder_names=["Disc 1", "Disc 4"], disc_tags=["1", "4"],
        extra_subfolders={"Disc 2": False, "Disc 3": False},
    )
    result = analyze_disc_track(data)
    plan = result.plan
    assert plan.blocked is False
    assert plan.subfolder_deletions == ["Disc 2", "Disc 3"]
    assert plan.renumber_renames == [("Disc 4", "Disc 2")]
    assert any("'Disc 2' holds no audio" in r and "will be deleted" in r for r in result.flag_reasons)
    assert result.disc_labels == {"Disc 1": "Disc 1", "Disc 4": "Disc 2"}


def test_empty_disc_folder_at_the_end_is_deleted_without_renumbering():
    data = _multi_disc([3, 3], extra_subfolders={"Disc 3": False})
    result = analyze_disc_track(data)
    assert result.plan.subfolder_deletions == ["Disc 3"]
    assert result.plan.renumber_renames == []
    assert result.plan.blocked is False


def test_renumbering_changes_the_padding_width_of_every_folder():
    # Four discs numbered 1, 2, 8, 12 are padded to two digits; as discs 1..4
    # they are padded to one.
    data = _multi_disc(
        [2, 2, 2, 2], folder_names=["Disc 01", "Disc 02", "Disc 08", "Disc 12"],
        disc_tags=["01", "02", "08", "12"],
    )
    result = analyze_disc_track(data)
    assert result.plan.renumber_renames == [
        ("Disc 01", "Disc 1"), ("Disc 02", "Disc 2"), ("Disc 08", "Disc 3"), ("Disc 12", "Disc 4"),
    ]
    targets = {path.split("/")[3]: t['discnumber'] for path, t in result.plan.tag_targets.items()}
    assert targets == {"Disc 01": "1", "Disc 02": "2", "Disc 08": "3", "Disc 12": "4"}


def test_discs_that_already_run_1_to_d_are_not_renumbered():
    result = analyze_disc_track(_multi_disc([3, 3, 3]))
    assert result.flag_reasons == []
    assert result.plan.renumber_renames == []
    assert result.plan.subfolder_deletions == []


def test_disc_folder_with_no_audio_that_holds_a_file_to_keep_blocks():
    # A True flag with no tracks inside is a .pdf (or another keep file other
    # than .cue/.log): deleting it cannot be undone.
    data = _multi_disc([3, 3], extra_subfolders={"Disc 3": True})
    result = analyze_disc_track(data)
    assert result.plan.blocked is True
    assert result.plan.manual_subfolders == ["Disc 3"]
    assert result.plan.subfolder_deletions == []
    assert any("holds no audio but holds a file to keep" in r for r in result.flag_reasons)


def test_renumbering_is_not_applied_to_a_blocked_album():
    # A non-disc subfolder that holds a file to keep blocks the album.
    data = _multi_disc(
        [3, 3], folder_names=["Disc 1", "Disc 3"], disc_tags=["1", "3"],
        extra_subfolders={"Bonus": True},
    )
    result = analyze_disc_track(data)
    assert result.plan.blocked is True
    assert result.plan.renumber_renames == [("Disc 3", "Disc 2")]
    assert result.plan.folder_renames_to_apply() == []  # Tier 1 only: no padding rename needed


def test_duplicate_disc_numbers_still_block_and_are_not_renumbered():
    data = _multi_disc([2, 2], folder_names=["Disc 1", "CD 1"], disc_tags=["1", "1"])
    result = analyze_disc_track(data)
    assert result.plan.blocked is True
    assert result.plan.renumber_renames == []
    assert any("duplicate disc numbers" in r for r in result.flag_reasons)


def test_disc_folders_are_left_alone_when_no_disc_holds_audio():
    data = DiscTrackInput(album_path="/lib/Album", subfolders={"Disc 1": False, "Disc 2": False}, tracks=[])
    result = analyze_disc_track(data)
    assert result.plan.subfolder_deletions == []
    assert result.plan.renumber_renames == []

################################################################################
### DISCNUMBER tag (multi-disc)
################################################################################

def test_discnumber_slash_total_is_a_tier2_fix_not_blocked():
    data = _multi_disc([5, 5], disc_tags=["1/2", "2/2"])
    result = analyze_disc_track(data)
    assert any("'/total' will be dropped" in r for r in result.flag_reasons)
    assert result.plan.blocked is False
    disc1 = next(t for t in data.tracks if t.disc_folder == "Disc 1")
    assert result.plan.tag_targets[disc1.full_path]['discnumber'] == "1"


def test_discnumber_non_numeric_is_blocked():
    data = _multi_disc([3, 3], disc_tags=["one", "two"])
    result = analyze_disc_track(data)
    assert any("is not a number" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_discnumber_padding_mismatch_is_planned():
    counts = [3] * 10
    folders = [f"Disc {str(i).zfill(2)}" for i in range(1, 11)]
    tags = [str(i) for i in range(1, 11)]  # unpadded
    data = _multi_disc(counts, folder_names=folders, disc_tags=tags)
    result = analyze_disc_track(data)
    assert any("does not match the folder" in r for r in result.flag_reasons)
    first_disc_one = next(t for t in data.tracks if t.disc_folder == "Disc 01")
    assert result.plan.tag_targets[first_disc_one.full_path]['discnumber'] == "01"
    assert result.plan.blocked is False


def test_mixed_discnumber_within_a_disc_is_flagged():
    data = _multi_disc([2, 2])
    data.tracks[1].discnumber_raw = "2"
    result = analyze_disc_track(data)
    assert any("disagree on DISCNUMBER" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_missing_discnumber_on_multi_disc_is_flagged():
    data = _multi_disc([2, 2])
    data.tracks[0].discnumber_raw = None
    result = analyze_disc_track(data)
    assert any("DISCNUMBER missing" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_discnumber_missing_on_every_track_is_set_from_the_folder():
    data = _multi_disc([2, 2, 2])
    for track in data.tracks:
        track.discnumber_raw = None
    result = analyze_disc_track(data)
    assert any("will be set from the disc folder" in r for r in result.flag_reasons)
    assert result.plan.blocked is False
    for track in data.tracks:
        expected = track.disc_folder.split()[-1]
        assert result.plan.tag_targets[track.full_path]['discnumber'] == expected


def test_discnumber_missing_on_every_track_with_a_loose_track_is_still_blocked():
    data = _multi_disc([2, 2])
    for track in data.tracks:
        track.discnumber_raw = None
    data.tracks.append(_track(None, '', '03', "03 - Loose.flac"))
    result = analyze_disc_track(data)
    assert result.plan.blocked is True

################################################################################
### TRACKNUMBER tag
################################################################################

def test_tracknumber_slash_total_is_a_tier2_fix_not_blocked():
    data = _single_disc(12)
    for i, t in enumerate(data.tracks, start=1):
        t.tracknumber_raw = f"{i}/12"
    result = analyze_disc_track(data)
    assert any("'/total' will be dropped" in r and "TRACKNUMBER" in r
               for r in result.flag_reasons)
    assert result.plan.blocked is False
    assert all(
        result.plan.tag_targets[t.full_path]['tracknumber'] == str(i).zfill(2)
        for i, t in enumerate(data.tracks, start=1)
    )


def test_tracknumber_slash_total_multi_disc_drops_and_restarts_per_disc():
    data = _multi_disc([10, 2])
    for folder, total in (("Disc 1", 10), ("Disc 2", 2)):
        disc_tracks = [t for t in data.tracks if t.disc_folder == folder]
        for i, t in enumerate(disc_tracks, start=1):
            t.tracknumber_raw = f"{i}/{total}"
    result = analyze_disc_track(data)
    assert result.plan.blocked is False
    assert any("'/total' will be dropped" in r for r in result.flag_reasons)
    disc2 = [t for t in data.tracks if t.disc_folder == "Disc 2"]
    assert [result.plan.tag_targets[t.full_path]['tracknumber'] for t in disc2] == ["01", "02"]


def test_tracknumber_non_numeric_still_blocks():
    data = _single_disc(3)
    data.tracks[1].tracknumber_raw = "A5"
    result = analyze_disc_track(data)
    assert any("not a bare number" in r and "TRACKNUMBER" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_no_tracknumber_anywhere_is_flagged():
    data = _single_disc(3)
    for t in data.tracks:
        t.tracknumber_raw = None
    result = analyze_disc_track(data)
    assert any("no track carries a TRACKNUMBER" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_track_number_gap_is_flagged_and_still_padded():
    data = _single_disc(3)
    data.tracks[2].tracknumber_raw = "4"  # 1, 2, 4
    result = analyze_disc_track(data)
    assert any("sequence is not 1..3" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_duplicate_track_number_is_flagged():
    data = _single_disc(3)
    data.tracks[2].tracknumber_raw = "2"  # 1, 2, 2
    result = analyze_disc_track(data)
    assert any("duplicate TRACKNUMBER" in r for r in result.flag_reasons)
    assert result.plan.blocked is True


def test_track_number_padding_only_is_dropped_from_report_but_planned():
    data = DiscTrackInput(
        album_path="/lib/Album",
        subfolders={},
        tracks=[_track(None, '', str(n), f"{n} - Track.flac") for n in range(1, 13)],
    )
    result = analyze_disc_track(data)
    # padding is the only problem -> no report row, but a live run pads it
    assert result.flag_reasons == []
    assert result.needs_padding is True
    assert result.plan.pad_targets[data.tracks[0].full_path] == "01"
    assert result.plan.blocked is False


def test_padding_reason_kept_when_something_else_is_also_wrong():
    # 12-track single disc, unpadded, with track 3 missing -> blocked for
    # the gap; the padding reason stays alongside the gap reason, and every
    # remaining track still gets a pad target.
    nums = [n for n in range(1, 13) if n != 3]
    data = DiscTrackInput(
        album_path="/lib/Album",
        subfolders={},
        tracks=[_track(None, '', str(n), f"{n} - Track.flac") for n in nums],
    )
    result = analyze_disc_track(data)
    assert result.plan.blocked is True
    assert any("sequence is not 1..11" in r for r in result.flag_reasons)
    assert any("not padded to 2 digit(s)" in r for r in result.flag_reasons)
    assert result.needs_padding is True
    assert result.plan.pad_targets[data.tracks[0].full_path] == "01"


def test_track_numbering_restarts_per_disc_is_clean():
    result = analyze_disc_track(_multi_disc([10, 8]))
    assert result.flag_reasons == []
    assert result.plan.tag_targets == {}


def test_continuous_cross_disc_numbering_is_renumbered_not_blocked():
    data = _multi_disc([3, 3])
    disc2 = [t for t in data.tracks if t.disc_folder == "Disc 2"]
    for number, track in zip(range(4, 7), disc2):
        track.tracknumber_raw = str(number).zfill(2)
    result = analyze_disc_track(data)
    assert any("continuing across discs" in r for r in result.flag_reasons)
    assert result.plan.blocked is False
    assert result.plan.tag_targets[disc2[0].full_path]['tracknumber'] == "1"
    assert result.plan.tag_targets[disc2[2].full_path]['tracknumber'] == "3"

################################################################################
### apply_disc_folder_renames / apply_subfolder_deletions
################################################################################

def _album_tree(tmp_path, layout):
    """
    layout: {relative_dir: [filenames]}. Creates the dirs and empty files
    under tmp_path/"Album". Returns the album path.
    """
    album = tmp_path / "Album"
    for rel, names in layout.items():
        folder = album / rel if rel else album
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_text("x")
    return album


def test_apply_disc_folder_renames_still_renames_a_blocked_albums_subtitle_folder(tmp_path):
    # A disc-folder rename never depends on resolving whatever else is
    # blocking the album -- plan.disc_folder_renames only ever holds an
    # unambiguous target (padding fixed, or a subtitle/date-range removed),
    # never the "combined disc" case, so it's safe on a blocked album too.
    album = _album_tree(tmp_path, {"Disc 01 - 1924-1927": ["1 - A.flac"]})

    plan = DiscTrackPlan(
        disc_folder_renames=[("Disc 01 - 1924-1927", "Disc 1")],
        removed_disc_text=[("Disc 01 - 1924-1927", "- 1924-1927")],
        blocked=True,
    )
    errors = apply_disc_folder_renames(str(album), plan)

    assert errors == []
    assert (album / "Disc 1").is_dir()
    assert not (album / "Disc 01 - 1924-1927").exists()


def test_apply_disc_folder_renames_leaves_a_genuinely_ambiguous_folder_alone(tmp_path):
    # A folder in manual_subfolders (a real "combined disc" ambiguity, or
    # any other folder a human has to resolve) is never in
    # disc_folder_renames, so it's untouched whether or not the album is
    # blocked.
    album = _album_tree(tmp_path, {"Disc 1 - 2": ["1 - A.flac"]})

    plan = DiscTrackPlan(manual_subfolders=["Disc 1 - 2"], blocked=True)
    errors = apply_disc_folder_renames(str(album), plan)

    assert errors == []
    assert (album / "Disc 1 - 2").is_dir()


def test_apply_disc_folder_renames_two_phase_swap(tmp_path):
    album = _album_tree(tmp_path, {"Disc 01": ["1 - A.flac"], "Disc 02": ["1 - B.flac"]})

    plan = DiscTrackPlan(disc_folder_renames=[("Disc 01", "Disc 1"), ("Disc 02", "Disc 2")])
    errors = apply_disc_folder_renames(str(album), plan)

    assert errors == []
    assert (album / "Disc 1").is_dir()
    assert (album / "Disc 2").is_dir()
    assert not (album / "Disc 01").exists()


def test_apply_disc_folder_renames_case_only_change(tmp_path):
    # On a case-insensitive share the target name resolves back to the
    # source folder itself, so os.path.exists(dest) is true. That used to
    # be misreported as "disc rename target already exists"; a case-only
    # fix must go through instead.
    album = _album_tree(tmp_path, {"DIsc 1": ["1 - A.flac"]})

    plan = DiscTrackPlan(disc_folder_renames=[("DIsc 1", "Disc 1")])
    errors = apply_disc_folder_renames(str(album), plan)

    assert errors == []
    assert [p.name for p in album.iterdir()] == ["Disc 1"]


def test_apply_disc_folder_renames_strips_disc_subtitle(tmp_path):
    album = _album_tree(tmp_path, {"Disc 1 - Studio": ["1 - A.flac"], "Disc 2": ["1 - B.flac"]})

    plan = DiscTrackPlan(disc_folder_renames=[("Disc 1 - Studio", "Disc 1")])
    errors = apply_disc_folder_renames(str(album), plan)

    assert errors == []
    assert (album / "Disc 1").is_dir()
    assert not (album / "Disc 1 - Studio").exists()


def test_apply_subfolder_deletions_deletes_non_disc_subfolder(tmp_path):
    album = _album_tree(tmp_path, {"": ["1 - A.flac"], "Artwork": ["front.jpg", "back.jpg"]})

    plan = DiscTrackPlan(subfolder_deletions=["Artwork"])
    errors = apply_subfolder_deletions(str(album), plan)

    assert errors == []
    assert not (album / "Artwork").exists()
    assert (album / "1 - A.flac").is_file()

################################################################################
### stage_disc_number / stage_track_number / rename_track_file
################################################################################

class _FakeAudio:
    """Minimal mutagen FLAC stand-in: dict .tags, list-wrapping setitem."""

    def __init__(self, tags):
        self.tags = dict(tags)

    def __setitem__(self, key, value):
        self.tags[key] = value if isinstance(value, list) else [value]


def test_stage_disc_number_pads():
    audio = _FakeAudio({'DiscNumber': ['3']})
    assert stage_disc_number(audio, '03') is True
    assert audio.tags['DiscNumber'] == ['03']


def test_stage_disc_number_drops_slash_total():
    audio = _FakeAudio({'DiscNumber': ['1/2']})
    assert stage_disc_number(audio, '1') is True
    assert audio.tags['DiscNumber'] == ['1']


def test_stage_disc_number_strips_when_target_none():
    audio = _FakeAudio({'Album': ['X'], 'DiscNumber': ['1']})
    assert stage_disc_number(audio, None) is True
    assert 'DiscNumber' not in audio.tags


def test_stage_disc_number_noop_when_already_correct():
    audio = _FakeAudio({'DiscNumber': ['03']})
    assert stage_disc_number(audio, '03') is False
    assert audio.tags['DiscNumber'] == ['03']


def test_stage_disc_number_noop_strip_when_absent():
    audio = _FakeAudio({'Album': ['X']})
    assert stage_disc_number(audio, None) is False


def test_stage_track_number_pads():
    audio = _FakeAudio({'TrackNumber': ['7']})
    assert stage_track_number(audio, '07') is True
    assert audio.tags['TrackNumber'] == ['07']


def test_stage_track_number_noop_when_already_correct():
    audio = _FakeAudio({'TrackNumber': ['07']})
    assert stage_track_number(audio, '07') is False


def test_stage_track_number_noop_when_target_none():
    audio = _FakeAudio({'TrackNumber': ['7']})
    assert stage_track_number(audio, None) is False
    assert audio.tags['TrackNumber'] == ['7']


def test_rename_track_file_pads_prefix(tmp_path):
    track = tmp_path / "7 - Song.flac"
    track.write_text("dummy")
    assert rename_track_file(str(track), '007') is None
    assert (tmp_path / "007 - Song.flac").is_file()
    assert not track.exists()


def test_rename_track_file_noop_when_already_padded(tmp_path):
    track = tmp_path / "007 - Song.flac"
    track.write_text("dummy")
    assert rename_track_file(str(track), '007') is None
    assert track.is_file()


def test_rename_track_file_left_alone_when_no_number_prefix(tmp_path):
    track = tmp_path / "Song.flac"
    track.write_text("dummy")
    assert rename_track_file(str(track), '007') is None
    assert track.is_file()


def test_rename_track_file_reports_when_target_exists(tmp_path):
    (tmp_path / "07 - Song.flac").write_text("dummy")
    clash = tmp_path / "7 - Song.flac"
    clash.write_text("dummy")
    error = rename_track_file(str(clash), '07')
    assert error is not None
    assert "already exists" in error

################################################################################
### Deleting empty discs and renumbering (apply)
################################################################################

def test_delete_then_renumber_moves_the_discs_into_the_freed_names(tmp_path, caplog):
    album = tmp_path / "Album"
    for name in ("Disc 1", "Disc 2", "Disc 3"):
        (album / name).mkdir(parents=True)
    (album / "Disc 1" / "01 - A.flac").write_text("x")
    (album / "Disc 2" / "Album - Disc 2.cue").write_text("x")  # no audio: goes with its folder
    (album / "Disc 3" / "01 - B.flac").write_text("x")
    plan = DiscTrackPlan(subfolder_deletions=["Disc 2"], renumber_renames=[("Disc 3", "Disc 2")])

    with caplog.at_level("WARNING"):
        deletion_errors = apply_subfolder_deletions(str(album), plan)
        rename_errors = apply_disc_folder_renames(str(album), plan)

    assert deletion_errors == [] and rename_errors == []
    assert sorted(p.name for p in album.iterdir()) == ["Disc 1", "Disc 2"]
    assert (album / "Disc 2" / "01 - B.flac").is_file()
    assert not (album / "Disc 2" / "Album - Disc 2.cue").exists()
    assert "Album - Disc 2.cue" in caplog.text  # the files that went are logged


def test_renaming_before_deleting_would_collide(tmp_path):
    album = tmp_path / "Album"
    for name in ("Disc 2", "Disc 3"):
        (album / name).mkdir(parents=True)
    plan = DiscTrackPlan(renumber_renames=[("Disc 3", "Disc 2")])

    errors = apply_disc_folder_renames(str(album), plan)

    assert any("target already exists" in e for e in errors)


def test_a_blocked_plan_applies_the_tier_1_renames_not_the_renumbering(tmp_path):
    album = tmp_path / "Album"
    for name in ("Disc 01", "Disc 03"):
        (album / name).mkdir(parents=True)
    plan = DiscTrackPlan(
        blocked=True,
        disc_folder_renames=[("Disc 01", "Disc 1")],
        renumber_renames=[("Disc 03", "Disc 2")],
    )

    assert apply_disc_folder_renames(str(album), plan) == []

    assert sorted(p.name for p in album.iterdir()) == ["Disc 03", "Disc 1"]
