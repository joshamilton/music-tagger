################################################################################
### popular.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared path decomposition for the popular library's fixed folder layout:
###   <Super-Genre>/<Genre>/<Artist>/[Grouping]/<Album>/[Disc N]/NN - Title.flac
### Used by catalog's "Genre vs Folder" and "Groupings" tabs, and by
### standardize --library-type popular --check genre.
################################################################################

################################################################################
### Import packages
################################################################################

import os
import re
from dataclasses import dataclass
from typing import Optional

from schema import LibrarySchema
from utils import normalize_nfc

################################################################################
### Constants
################################################################################

# A disc folder is dropped when locating the album folder.
_DISC_FOLDER_RE = re.compile(r'^(?:cd|disc|disk)\s*\d+', re.IGNORECASE)

################################################################################
### Define types
################################################################################

@dataclass
class PopularPath:
    """
    One popular-library path, split into its folder-structure parts.

    Attributes:
        super_genre: Top-level folder.
        genre_segments: The Genre folder, as a single-element list;
            empty if the path is too shallow to contain one. A list (not a
            bare string) so callers that report on it (Genre vs Folder's
            'Folder Depth') don't need a special case for "none".
        artist: Artist folder name, or None if the path is too
            shallow to contain one.
        grouping: Whatever sits between the artist and the
            album, verbatim (joined with '/' if there is more than one
            level), or None if there isn't one. Not name-matched against any
            list -- the target layout fixes the Genre and Artist folders by
            position, so anything left over is the Grouping, whatever it is
            called.
        album_path: Absolute path to the album folder.
        album_basename: Basename of album_path, or None if no
            album folder could be located.
    """
    super_genre: str
    genre_segments: list[str]
    artist: Optional[str]
    grouping: Optional[str]
    album_path: str
    album_basename: Optional[str]

################################################################################
### Define functions
################################################################################

def find_library_root(dir_path: str, schema: LibrarySchema) -> str:
    """
    Find the library root for either library type: the folder whose files
    are never deleted, and where reports go by default. For popular it is
    found from dir_path with resolve_library_root; classical has no
    Super-Genre folders, so its root is dir_path itself.

    Args:
        dir_path: Starting directory, typically --dir.
        schema: The schema for this run's --library-type.

    Returns:
        The library root, as an absolute path.
    """
    if schema.library_type == 'popular':
        return resolve_library_root(dir_path, schema)
    return os.path.abspath(dir_path)


def resolve_library_root(dir_path: str, schema: LibrarySchema) -> str:
    """
    Find the popular-library root (the folder whose immediate children are
    the ten Super-Genre folders), starting from dir_path -- which may
    already be the root, a Super-Genre folder, a Genre folder, or anywhere
    further down (an Artist folder, a Grouping folder, an album).

    Walks all the way up to the filesystem root, and uses the outermost
    (closest to the filesystem root) ancestor -- dir_path itself, or any
    ancestor -- whose name exactly matches one of schema.super_genres;
    that folder's parent is the root. If no ancestor matches (dir_path is
    already the root, or isn't under a recognized Super-Genre at all),
    dir_path itself is returned, unchanged.

    The walk can't stop at the *first* match it finds: several Super-Genres
    have an eponymous catch-all Genre inside them (config/library-schema.yml
    has a "Rock" Genre under the "Rock" Super-Genre, and the same for
    "Jazz", "Electronic", and "World Music"). Starting from an Artist
    folder under one of those -- e.g. ".../Rock/Rock/Zevon, Warren" -- the
    first name match walking upward is the inner "Rock" (the Genre folder),
    one level too shallow; every folder below it would then be read off by
    one. The real Super-Genre folder is always the shallowest level in the
    tree, so it is always the *last* match found once the walk reaches the
    filesystem root, however many deeper folders coincidentally share its
    name.

    Args:
        dir_path: Starting directory, typically --dir.
        schema: The popular schema (needs super_genres).

    Returns:
        The resolved library root, as an absolute path.
    """
    current = os.path.abspath(dir_path)
    outermost_match = None
    while True:
        # normalize_nfc: a folder name enumerated off an SMB share (or a
        # --dir tab-completed on macOS) can be NFD, while schema keys are
        # NFC; compare in one form.
        if normalize_nfc(os.path.basename(current)) in schema.super_genres:
            outermost_match = current
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    if outermost_match is not None:
        return os.path.dirname(outermost_match)
    return os.path.abspath(dir_path)


def library_scope_depth(dir_path: str, root_dir: str) -> int:
    """
    How many folders below root_dir dir_path sits.

    0 if dir_path is root_dir itself, 1 if dir_path is a Super-Genre
    folder, 2 a Genre folder, and so on.

    Args:
        dir_path: The directory to measure (typically --dir).
        root_dir: The library root, e.g. from resolve_library_root.

    Returns:
        The depth.
    """
    rel = os.path.relpath(os.path.abspath(dir_path), root_dir)
    if rel == os.curdir:
        return 0
    return len(rel.split(os.sep))


def decompose_popular_track_path(path: str, root_dir: str) -> Optional[PopularPath]:
    """
    Split a popular-library path into its folder-structure parts.

    Strips the filename and a trailing "Disc N" folder to locate the album
    folder. Of what remains between the Super-Genre and the album: the
    layout is fixed, so the first folder is always the Genre and the next
    is always the Artist; anything left over before the album is the
    Grouping, however many levels and whatever it is called.

    Args:
        path: Absolute track (or album) path under root_dir.
        root_dir: The library root (see resolve_library_root).

    Returns:
        The path's parts, or None if path is not under root_dir, or is
        root_dir itself.
    """
    try:
        rel = os.path.relpath(path, root_dir)
    except ValueError:
        return None
    if rel == os.curdir or rel.startswith(os.pardir + os.sep) or rel == os.pardir:
        return None

    # normalize_nfc: names enumerated off an SMB share come back decomposed
    # (NFD), while tag values (utils.get_tag) and schema keys are NFC.
    # Normalize here, the single funnel for every PopularPath field, so
    # every downstream folder-vs-tag comparison is normalization-safe.
    # album_path is the one exception: it must name the real folder, and on
    # such a share a folder stored as NFD is only found by its NFD name. It is
    # built from the raw segments, so a rename or move can open it.
    raw_segments = rel.split(os.sep)
    segments = [normalize_nfc(segment) for segment in raw_segments]
    if len(segments) < 2:
        return None

    super_genre = segments[0]
    file_segments = segments[:-1]                        # drop the filename
    if len(file_segments) >= 2 and _DISC_FOLDER_RE.match(file_segments[-1]):
        album_segments = file_segments[:-1]               # drop a trailing "Disc N"
    else:
        album_segments = file_segments
    raw_album_segments = raw_segments[:len(album_segments)]
    album_path = os.path.join(root_dir, *raw_album_segments) if raw_album_segments else root_dir
    album_basename = album_segments[-1] if album_segments else None

    between = album_segments[1:-1]                        # Genre, Artist, [Grouping...]
    if not between:
        genre_segments, artist, grouping = [], None, None
    elif len(between) == 1:
        genre_segments, artist, grouping = [between[0]], None, None
    elif len(between) == 2:
        genre_segments, artist, grouping = [between[0]], between[1], None
    else:
        genre_segments, artist, grouping = [between[0]], between[1], '/'.join(between[2:])

    return PopularPath(
        super_genre=super_genre,
        genre_segments=genre_segments,
        artist=artist,
        grouping=grouping,
        album_path=album_path,
        album_basename=album_basename,
    )
