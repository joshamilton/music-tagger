################################################################################
### tag_normalize.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared per-tag normalization for standardize: whitespace trimming,
### TitleCase, and semicolon-list formatting.
###
### Every function here is generic -- classical and popular each call them
### with their own list of tag keys or their own normalize function.
### None of collapse_multivalue_tags(), trim_tags(), or
### stage_normalized_field() saves an open FLAC handle; the caller saves
### once after staging every change it wants to make to that file.
################################################################################

################################################################################
### Import packages
################################################################################

from typing import Callable, Container, Iterable, Optional

from titlecase import titlecase

from audio_backend import AudioFile
from utils import get_tag, has_untrimmed_whitespace, strip_whitespace_defect, trim_whitespace

################################################################################
### Define functions
################################################################################

def collapse_multivalue_tags(audio: AudioFile, keys: Iterable[str]) -> bool:
    """
    Stage a collapse-to-one-comment fix on an open FLAC handle for the
    given tag keys: a key currently holding more than one raw Vorbis
    comment is rewritten as a single comment, its values joined with
    '; ', in existing order. Does not call audio.save() -- same staging
    contract as trim_tags.

    Every tag in this codebase is meant to hold at most one raw Vorbis
    value; a multi-valued tag is that one string holding a ';'-joined
    list (see normalize_name_list_field, split_and_alphabetize). A file
    that hasn't been through this fix yet -- imported from another tool,
    or tagged before this convention -- may still have more than one raw
    value under a key; this is what brings it into line.

    Args:
        audio: An already-open FLAC or MP3 handle.
        keys: Tag keys to check and collapse.

    Returns:
        True if any tag was collapsed.
    """
    changed = False
    if audio.tags is None:
        return changed
    lower_map = {key.lower(): key for key in audio.tags.keys()}
    for key in keys:
        actual = lower_map.get(key.lower())
        if actual is None:
            continue
        values = list(audio.tags[actual])
        if len(values) <= 1:
            continue
        audio[actual] = '; '.join(values)
        changed = True
    return changed


def trim_tags(audio: AudioFile, keys: Iterable[str]) -> bool:
    """
    Stage a whitespace trim on an open FLAC handle for the given tag keys.

    Matches keys case-insensitively against whatever tags the file
    actually has, and trims every value of a multi-valued tag
    independently. Does not call audio.save() -- the caller saves once
    after every staging step it wants applied to this file.

    Args:
        audio: An already-open FLAC or MP3 handle.
        keys: Tag keys to check and trim.

    Returns:
        True if any tag value was changed.
    """
    changed = False
    if audio.tags is None:
        return changed
    lower_map = {key.lower(): key for key in audio.tags.keys()}
    for key in keys:
        actual = lower_map.get(key.lower())
        if actual is None:
            continue
        values = list(audio.tags[actual])
        cleaned = [
            strip_whitespace_defect(value) if has_untrimmed_whitespace(value) else value
            for value in values
        ]
        if cleaned != values:
            audio[actual] = cleaned
            changed = True
    return changed


def titlecase_value(value: Optional[str]) -> Optional[str]:
    """
    TitleCase one string via the titlecase package. None/empty passes through unchanged.

    Args:
        value: The string to TitleCase.

    Returns:
        The TitleCased string, or value unchanged if it is None or empty.
    """
    if not value:
        return value
    return titlecase(value)


def titlecase_unless_excepted(value: Optional[str], exceptions: Container[str]) -> Optional[str]:
    """
    TitleCase value, unless it's exactly one of exceptions.

    The open-ended counterpart to titlecase_or_leave: most values (e.g.
    ARTIST names) don't come from a closed vocabulary, so there's nothing to
    validate the TitleCase result against. Instead, a short, explicit list
    of values (see config/library-schema.yml's titlecase_exceptions) is
    passed straight through untouched -- e.g. 'ABBA' or 'AC/DC', which the
    titlecase package's own capitalization rules would otherwise mangle.

    Args:
        value: The tag value to consider.
        exceptions: Values to leave untouched.

    Returns:
        value unchanged if it's in exceptions, else its TitleCased form.
    """
    if not value:
        return value
    if value in exceptions:
        return value
    return titlecase(value)


def titlecase_or_leave(value: Optional[str], allowed_values: Container[str]) -> Optional[str]:
    """
    TitleCase value only when doing so is what makes it match one of
    allowed_values, and only when it actually succeeds.

    Guards against the titlecase package mangling an already-valid value
    (e.g. "R&B" -> "R&b", per the package's own capitalization rules): a
    value already in allowed_values is returned unchanged; otherwise, the
    TitleCase version is used only if THAT is in allowed_values;
    otherwise the original value is returned unchanged, left exactly as
    it was for whatever validation flagged it in the first place.

    Args:
        value: The tag value to consider.
        allowed_values: The set of values that count as valid.

    Returns:
        value, unmodified or TitleCased, per the rule above.
    """
    if not value:
        return value
    if value in allowed_values:
        return value
    candidate = titlecase(value)
    if candidate in allowed_values:
        return candidate
    return value


def split_and_alphabetize(
    value: Optional[str],
    *,
    titlecase_each: bool = True,
    exceptions: Container[str] = frozenset(),
) -> Optional[str]:
    """
    Split a semicolon-delimited value into tokens, trim (and by default
    TitleCase) each token (a token ending in an ellipsis keeps one trailing
    space, see utils.trim_whitespace), sort alphabetically (case-insensitive), and
    rejoin with '; '.

    Does not reorder a token into "Last, First" form or attempt any
    band-name detection -- that reordering, where wanted, is left to
    manual review via a bulk-retag CSV (see retag.py).

    Args:
        value: A semicolon-delimited tag value, e.g. "the who; pixies".
        titlecase_each: Whether to TitleCase each token before sorting
            (default True).
        exceptions: Tokens to leave untouched instead of TitleCasing (see
            titlecase_unless_excepted). Only consulted when titlecase_each
            is True.

    Returns:
        The tokens, TitleCased (if requested), sorted, and rejoined with
        '; '. Empty/None input passes through unchanged.
    """
    if not value:
        return value
    tokens = [trim_whitespace(token) for token in value.split(';') if token.strip()]
    if not tokens:
        return value
    if titlecase_each:
        tokens = [titlecase_unless_excepted(token, exceptions) for token in tokens]
    tokens.sort(key=str.casefold)
    return '; '.join(tokens)


def flip_to_last_first(name: str) -> str:
    """
    Convert 'First Last' to 'Last, First'; leave names already containing a comma as-is.

    Args:
        name: A personal name.

    Returns:
        The name in 'Last, First' form.
    """
    name = name.strip()
    if ',' in name:
        return name
    parts = name.split()
    if len(parts) < 2:
        return name
    return f"{parts[-1]}, {' '.join(parts[:-1])}"


def stored_last_name_key(display_name: str) -> str:
    """
    Sort key for a 'Last, First' formatted name: the text before the first comma.

    Args:
        display_name: A name, normally in 'Last, First' form.

    Returns:
        The casefolded last name.
    """
    display_name = display_name.strip()
    if ',' in display_name:
        return display_name.split(',', 1)[0].strip().casefold()
    return display_name.casefold()


def normalize_name_list_field(raw: Optional[str]) -> Optional[str]:
    """
    Normalize a raw ';'-delimited personal-name-list tag value for storage:
    - Split on ';'
    - Flip each person to 'Last, First'
    - Drop exact duplicates (post-flip)
    - Sort alphabetically by last name
    - Rejoin with '; '

    Used for any multi-valued tag whose people are stored 'Last, First'
    (classical's Soloists and Composer).

    Args:
        raw: A ';'-delimited tag value, e.g. "Isaac Stern; Ax, Emmanuel".

    Returns:
        The people, normalized, deduped, sorted, and rejoined with '; '.
        Empty/None input passes through unchanged.
    """
    if not raw:
        return raw
    people = []
    seen = set()
    for part in raw.split(';'):
        part = part.strip()
        if not part:
            continue
        flipped = flip_to_last_first(part)
        if flipped not in seen:
            seen.add(flipped)
            people.append(flipped)
    if not people:
        return raw
    people.sort(key=stored_last_name_key)
    return '; '.join(people)


def stage_normalized_field(
    audio: AudioFile, tag_key: str, normalize_fn: Callable[[str], str]
) -> bool:
    """
    Stage normalize_fn's transform on one open FLAC tag in place if it
    changes the value. Does not save -- same staging contract as trim_tags.

    Args:
        audio: An already-open FLAC or MP3 handle.
        tag_key: Tag key to read and, if changed, write back.
        normalize_fn: Takes the current string value, returns the
            normalized value.

    Returns:
        True if the tag was changed.
    """
    current = get_tag(audio, tag_key)
    if not current:
        return False
    normalized = normalize_fn(current)
    if normalized == current:
        return False
    audio[tag_key] = normalized
    return True
