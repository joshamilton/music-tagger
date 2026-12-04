################################################################################
### test_tag_normalize.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for the shared tag-normalization helpers (whitespace trim,
### TitleCase, semicolon split/sort), independent of either standardize
### module.
################################################################################

################################################################################
### Import packages
################################################################################

from src.tag_normalize import (
    collapse_multivalue_tags,
    flip_to_last_first,
    normalize_name_list_field,
    split_and_alphabetize,
    stage_normalized_field,
    titlecase_or_leave,
    titlecase_unless_excepted,
    titlecase_value,
    trim_tags,
)

################################################################################
### Fake FLAC handle
################################################################################

class _FakeAudio:
    """Writable FLAC stand-in, case-insensitive keys like real mutagen tags."""

    def __init__(self, tags):
        self.tags = dict(tags)
        self.saved = 0

    def __setitem__(self, key, value):
        for existing in [k for k in self.tags if k.lower() == key.lower() and k != key]:
            del self.tags[existing]
        self.tags[key] = list(value) if isinstance(value, list) else [value]

    def save(self):
        self.saved += 1

################################################################################
### collapse_multivalue_tags
################################################################################

def test_collapse_multivalue_tags_joins_raw_multiple_values():
    audio = _FakeAudio({'ARTIST': ['Miles Davis', 'John Coltrane']})
    changed = collapse_multivalue_tags(audio, ['ARTIST'])
    assert changed is True
    assert audio.tags['ARTIST'] == ['Miles Davis; John Coltrane']


def test_collapse_multivalue_tags_preserves_existing_order():
    audio = _FakeAudio({'ARTIST': ['John Coltrane', 'Miles Davis']})
    collapse_multivalue_tags(audio, ['ARTIST'])
    assert audio.tags['ARTIST'] == ['John Coltrane; Miles Davis']


def test_collapse_multivalue_tags_no_change_for_a_single_value():
    audio = _FakeAudio({'ARTIST': ['Miles Davis']})
    changed = collapse_multivalue_tags(audio, ['ARTIST'])
    assert changed is False
    assert audio.tags['ARTIST'] == ['Miles Davis']


def test_collapse_multivalue_tags_matches_keys_case_insensitively():
    audio = _FakeAudio({'artist': ['Miles Davis', 'John Coltrane']})
    changed = collapse_multivalue_tags(audio, ['ARTIST'])
    assert changed is True
    assert audio.tags['artist'] == ['Miles Davis; John Coltrane']


def test_collapse_multivalue_tags_ignores_keys_not_present():
    audio = _FakeAudio({'ARTIST': ['Miles Davis', 'John Coltrane']})
    changed = collapse_multivalue_tags(audio, ['ALBUM', 'GENRE'])
    assert changed is False
    assert audio.tags['ARTIST'] == ['Miles Davis', 'John Coltrane']


def test_collapse_multivalue_tags_no_tags_at_all():
    audio = _FakeAudio({})
    audio.tags = None
    assert collapse_multivalue_tags(audio, ['ARTIST']) is False

################################################################################
### trim_tags
################################################################################

def test_trim_tags_strips_leading_and_trailing_whitespace():
    audio = _FakeAudio({'ARTIST': [' Davis, Miles '], 'ALBUM': ['Kind of Blue']})
    changed = trim_tags(audio, ['ARTIST', 'ALBUM'])
    assert changed is True
    assert audio.tags['ARTIST'] == ['Davis, Miles']
    assert audio.tags['ALBUM'] == ['Kind of Blue']


def test_trim_tags_matches_keys_case_insensitively():
    audio = _FakeAudio({'artist': [' Davis, Miles ']})
    changed = trim_tags(audio, ['ARTIST'])
    assert changed is True
    assert audio.tags['artist'] == ['Davis, Miles']


def test_trim_tags_trims_every_value_of_a_multivalue_tag():
    audio = _FakeAudio({'ARTIST': [' Davis, Miles', 'Coltrane, John ']})
    trim_tags(audio, ['ARTIST'])
    assert audio.tags['ARTIST'] == ['Davis, Miles', 'Coltrane, John']


def test_trim_tags_no_change_when_nothing_to_trim():
    audio = _FakeAudio({'ARTIST': ['Davis, Miles']})
    changed = trim_tags(audio, ['ARTIST'])
    assert changed is False
    assert audio.tags['ARTIST'] == ['Davis, Miles']


def test_trim_tags_ignores_keys_not_present():
    audio = _FakeAudio({'ARTIST': [' Davis, Miles ']})
    changed = trim_tags(audio, ['ALBUM', 'GENRE'])
    assert changed is False
    assert audio.tags['ARTIST'] == [' Davis, Miles ']


def test_trim_tags_no_tags_at_all():
    audio = _FakeAudio({})
    audio.tags = None
    assert trim_tags(audio, ['ARTIST']) is False

################################################################################
### titlecase_value
################################################################################

def test_titlecase_value_applies_english_title_case():
    assert titlecase_value('the dark side of the moon') == 'The Dark Side of the Moon'


def test_titlecase_value_passes_through_empty_and_none():
    assert titlecase_value('') == ''
    assert titlecase_value(None) is None

################################################################################
### titlecase_or_leave (the GENRE TitleCase-or-leave-alone rule)
################################################################################

ALLOWED_GENRES = {'R&B', 'Hip-Hop', 'Rock', 'Jazz'}


def test_titlecase_or_leave_returns_already_valid_value_untouched():
    # "R&B" titlecases to "R&b" (per the titlecase package's own rules),
    # which is NOT in allowed_genres -- an already-valid value must never
    # be mangled by a blind titlecase pass.
    assert titlecase_or_leave('R&B', ALLOWED_GENRES) == 'R&B'


def test_titlecase_or_leave_rescues_a_case_drifted_value():
    assert titlecase_or_leave('rock', ALLOWED_GENRES) == 'Rock'


def test_titlecase_or_leave_leaves_an_unfixable_value_unchanged():
    # "Hip Hop" titlecases to "Hip Hop" (still not "Hip-Hop"), so the
    # original is returned unchanged rather than a half-fixed value.
    assert titlecase_or_leave('Hip Hop', ALLOWED_GENRES) == 'Hip Hop'


def test_titlecase_or_leave_passes_through_empty_and_none():
    assert titlecase_or_leave('', ALLOWED_GENRES) == ''
    assert titlecase_or_leave(None, ALLOWED_GENRES) is None

################################################################################
### titlecase_unless_excepted (the ARTIST TitleCase-unless-excepted rule)
################################################################################

ARTIST_EXCEPTIONS = {'ABBA', 'AC/DC', "Guns 'n' Roses"}


def test_titlecase_unless_excepted_leaves_an_exception_untouched():
    # "AC/DC" titlecases to "Ac/Dc" (per the titlecase package's own
    # rules); an excepted value must never be mangled by a blind pass.
    assert titlecase_unless_excepted('AC/DC', ARTIST_EXCEPTIONS) == 'AC/DC'


def test_titlecase_unless_excepted_titlecases_a_non_exception():
    assert titlecase_unless_excepted('the who', ARTIST_EXCEPTIONS) == 'The Who'


def test_titlecase_unless_excepted_passes_through_empty_and_none():
    assert titlecase_unless_excepted('', ARTIST_EXCEPTIONS) == ''
    assert titlecase_unless_excepted(None, ARTIST_EXCEPTIONS) is None

################################################################################
### split_and_alphabetize
################################################################################

def test_split_and_alphabetize_titlecases_splits_and_sorts():
    result = split_and_alphabetize('the who; pixies')
    assert result == 'Pixies; The Who'


def test_split_and_alphabetize_sorts_case_insensitively():
    result = split_and_alphabetize('zappa; Beefheart', titlecase_each=False)
    assert result == 'Beefheart; zappa'


def test_split_and_alphabetize_keeps_one_trailing_space_after_an_ellipsis():
    assert split_and_alphabetize('For My Pain ... ') == 'For My Pain ... '
    assert split_and_alphabetize('For My Pain ... ; Abba') == 'Abba; For My Pain ... '

def test_split_and_alphabetize_trims_whitespace_around_tokens():
    result = split_and_alphabetize(' Pixies ;  The Who ', titlecase_each=False)
    assert result == 'Pixies; The Who'


def test_split_and_alphabetize_single_value_no_semicolon():
    assert split_and_alphabetize('the who') == 'The Who'


def test_split_and_alphabetize_passes_through_empty_and_none():
    assert split_and_alphabetize('') == ''
    assert split_and_alphabetize(None) is None


def test_split_and_alphabetize_does_not_reorder_to_last_first():
    # No "Last, First" / band-name reformatting -- that's manual-review only.
    result = split_and_alphabetize('Dave Matthews Band; The Marshall Tucker Band')
    assert result == 'Dave Matthews Band; The Marshall Tucker Band'


def test_split_and_alphabetize_leaves_exceptions_untouched():
    result = split_and_alphabetize('ac/dc; the who', exceptions={'ac/dc'})
    # "ac/dc" is left exactly as given (not even TitleCased), since it's
    # matched and skipped before titlecase() ever runs on it; "the who" is
    # not an exception and TitleCases as usual.
    assert result == 'ac/dc; The Who'


def test_split_and_alphabetize_exceptions_default_titlecases_everything():
    result = split_and_alphabetize('ac/dc; the who')
    assert result == 'Ac/Dc; The Who'

################################################################################
### flip_to_last_first
################################################################################

def test_flip_to_last_first():
    assert flip_to_last_first("Isaac Stern") == "Stern, Isaac"
    assert flip_to_last_first("Stern, Isaac") == "Stern, Isaac"

################################################################################
### normalize_name_list_field
################################################################################

def test_normalize_name_list_field_flip_sort_join():
    assert normalize_name_list_field("Isaac Stern; Ax, Emmanual") == "Ax, Emmanual; Stern, Isaac"


def test_normalize_name_list_field_dedupes_after_flip():
    assert normalize_name_list_field("Isaac Stern; Stern, Isaac") == "Stern, Isaac"


def test_normalize_name_list_field_empty_input():
    assert normalize_name_list_field('') == ''

################################################################################
### stage_normalized_field
################################################################################

def test_stage_normalized_field_reorders_soloists():
    audio = _FakeAudio({'Soloists': ['Isaac Stern; Ax, Emmanual']})
    assert stage_normalized_field(audio, 'Soloists', normalize_name_list_field) is True
    assert audio.tags['Soloists'] == ['Ax, Emmanual; Stern, Isaac']


def test_stage_normalized_field_noop_when_already_normalized():
    audio = _FakeAudio({'Soloists': ['Ax, Emmanual; Stern, Isaac']})
    assert stage_normalized_field(audio, 'Soloists', normalize_name_list_field) is False


def test_stage_normalized_field_noop_when_tag_absent():
    audio = _FakeAudio({'Album': ['Recital']})
    assert stage_normalized_field(audio, 'Soloists', normalize_name_list_field) is False
