################################################################################
### tag_normalize.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared per-tag normalization for standardize: whitespace trimming,
### TitleCase, and semicolon-list formatting.
###
### trim_tags() and split_and_alphabetize() are generic -- classical and
### popular each call them with their own list of tag keys. Neither
### function saves an open FLAC handle; the caller saves once after
### staging every change it wants to make to that file.
################################################################################

################################################################################
### Import packages
################################################################################

from titlecase import titlecase

from utils import has_untrimmed_whitespace, strip_whitespace_defect

################################################################################
### Define functions
################################################################################

def trim_tags(audio, keys):
    """
    Stage a whitespace trim on an open FLAC handle for the given tag keys.

    Matches keys case-insensitively against whatever tags the file
    actually has, and trims every value of a multi-valued tag
    independently. Does not call audio.save() -- the caller saves once
    after every staging step it wants applied to this file.

    Args:
        audio (FLAC): An already-open mutagen FLAC handle.
        keys (iterable): Tag keys to check and trim.

    Returns:
        bool: True if any tag value was changed.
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


def titlecase_value(value):
    """TitleCase one string via the titlecase package. None/empty passes through unchanged."""
    if not value:
        return value
    return titlecase(value)


def titlecase_or_leave(value, allowed_values):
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
        value (str): The tag value to consider.
        allowed_values (Container): The set of values that count as valid.

    Returns:
        str: value, unmodified or TitleCased, per the rule above.
    """
    if not value:
        return value
    if value in allowed_values:
        return value
    candidate = titlecase(value)
    if candidate in allowed_values:
        return candidate
    return value


def split_and_alphabetize(value, *, titlecase_each=True):
    """
    Split a semicolon-delimited value into tokens, trim (and by default
    TitleCase) each token, sort alphabetically (case-insensitive), and
    rejoin with '; '.

    Does not reorder a token into "Last, First" form or attempt any
    band-name detection -- that reordering, where wanted, is left to
    manual review via a bulk-retag CSV (see retag.py).

    Args:
        value (str): A semicolon-delimited tag value, e.g. "the who; pixies".
        titlecase_each (bool): Whether to TitleCase each token before
            sorting (default True).

    Returns:
        str: The tokens, TitleCased (if requested), sorted, and rejoined
            with '; '. Empty/None input passes through unchanged.
    """
    if not value:
        return value
    tokens = [token.strip() for token in value.split(';') if token.strip()]
    if not tokens:
        return value
    if titlecase_each:
        tokens = [titlecase_value(token) for token in tokens]
    tokens.sort(key=str.casefold)
    return '; '.join(tokens)
