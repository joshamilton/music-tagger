################################################################################
### schema.py
### Copyright (c) 2026, Joshua J Hamilton
### Per-library tag and field schema, loaded once from config/library-schema.yml.
### This is the single source of truth for the field lists that cleanup, read,
### catalog, and standardize need. Each command picks its schema with the
### --library-type flag.
################################################################################

################################################################################
### Import packages
################################################################################

import os
from dataclasses import dataclass

import yaml

from utils import get_repo_root, normalize_nfc

################################################################################
### Constants
################################################################################

LIBRARY_TYPES = ('classical', 'popular')

SCHEMA_FILE = os.path.join(get_repo_root(), 'config', 'library-schema.yml')

################################################################################
### Define functions
################################################################################

def to_snake_case(name):
    """
    Convert a display-style tag name to a snake_case database column name.

    Args:
        name (str): Tag display name, e.g. 'Year Recorded' or 'Catalog #'.

    Returns:
        str: snake_case column name, e.g. 'year_recorded' or 'catalog_number'.
    """
    name = name.replace('#', 'Number')
    result = []
    for i, char in enumerate(name):
        if char.isupper() and i > 0:
            result.append('_')
        result.append(char)
    name = ''.join(result).replace(' ', '_')
    while '__' in name:
        name = name.replace('__', '_')
    return name.lower()


@dataclass
class UniqueTab:
    """
    How to build one XLSX summary tab.

    Attributes:
        fields (list): Catalog display names the tab draws on.
        combine (bool): False -> one row per distinct tuple of `fields` (the
            classical 'Unique Works' shape; a single-field list gives a
            one-column list of that field's distinct values). True -> pool
            every distinct value of every field in `fields` into one deduped,
            sorted column.
        column (str): Header for the pooled column when `combine` is True
            (the first name in `fields`).
    """
    fields: list
    combine: bool
    column: str


@dataclass
class LibrarySchema:
    """
    Resolved tag/field schema for one library type.

    Attributes:
        library_type (str): 'classical' or 'popular'.
        allowed_tags (list): Tag keys cleanup keeps; also the read-mode
            spreadsheet columns.
        catalog_field_names (list): Catalog columns, in display order.
        catalog_read_keys (dict): Display name -> list of Vorbis keys to read
            for that field (first non-empty wins, matched case-insensitively).
        multivalue_fields (frozenset): Display names whose tag may hold more
            than one value; catalog keeps every value, joined with '; '.
        field_column_map (dict): Display name -> snake_case column name.
        track_columns (list): ['audio_md5', 'path', 'last_seen'] followed by the
            snake_case catalog columns, in order.
        unique_tabs (dict): XLSX summary tab title -> UniqueTab describing how
            to build it.
        genres (dict): Super-Genre folder name -> frozenset of allowed Genre
            names. Empty for classical.
        super_genres (frozenset): The Super-Genre folder names (genres' keys).
        allowed_genres (frozenset): Every allowed Genre name, across all
            Super-Genres.
        genre_to_super_genre (dict): Genre name -> the one Super-Genre it
            belongs to.
        allowed_groupings (frozenset): Allowed Grouping folder names (the
            folder directly under Artist). Empty for classical.
        titlecase_exceptions (dict): Tag field name (e.g. 'artist') ->
            frozenset of values TitleCase must leave untouched. Empty for
            classical, which has no TitleCase step.
    """
    library_type: str
    allowed_tags: list
    catalog_field_names: list
    catalog_read_keys: dict
    multivalue_fields: frozenset
    field_column_map: dict
    track_columns: list
    unique_tabs: dict
    genres: dict
    super_genres: frozenset
    allowed_genres: frozenset
    genre_to_super_genre: dict
    allowed_groupings: frozenset
    titlecase_exceptions: dict


def _parse_catalog_fields(raw_fields):
    """
    Parse a catalog_fields list of strings and/or {name, keys, multivalue} maps.

    Returns:
        tuple: (names, read_keys, multivalue_fields)
    """
    names = []
    read_keys = {}
    multivalue_fields = set()
    for entry in raw_fields:
        if isinstance(entry, str):
            name, keys, is_multivalue = entry, [entry], False
        elif isinstance(entry, dict) and entry.get('name'):
            name = entry['name']
            keys = list(entry.get('keys') or [name])
            is_multivalue = bool(entry.get('multivalue', False))
        else:
            raise ValueError(f"Invalid catalog_fields entry: {entry!r}")
        names.append(name)
        read_keys[name] = keys
        if is_multivalue:
            multivalue_fields.add(name)
    return names, read_keys, multivalue_fields


def _parse_genres(raw_genres, library_type):
    """
    Parse a genres mapping (Super-Genre folder name -> list of allowed Genre
    names) from raw YAML.

    Returns:
        tuple: (genres, super_genres, allowed_genres, genre_to_super_genre).
            genres (dict): Super-Genre name -> frozenset of Genre names.
            super_genres (frozenset): genres' keys.
            allowed_genres (frozenset): every Genre name, across all
                Super-Genres.
            genre_to_super_genre (dict): Genre name -> its one Super-Genre.

    Raises:
        ValueError: If raw_genres is malformed, or a Genre name is listed
            under more than one Super-Genre.
    """
    if not raw_genres:
        return {}, frozenset(), frozenset(), {}
    if not isinstance(raw_genres, dict):
        raise ValueError(f"library-schema.yml: '{library_type}.genres' is not a mapping.")

    genres = {}
    genre_to_super_genre = {}
    for raw_super_genre, genre_list in raw_genres.items():
        if not isinstance(genre_list, list) or not genre_list:
            raise ValueError(
                f"library-schema.yml: '{library_type}.genres' entry for "
                f"'{raw_super_genre}' is not a non-empty list."
            )
        # NFC-normalize the names here so they compare equal to folder
        # names read off the filesystem (which an SMB share returns as NFD).
        super_genre = normalize_nfc(raw_super_genre)
        genre_list = [normalize_nfc(genre) for genre in genre_list]
        genres[super_genre] = frozenset(genre_list)
        for genre in genre_list:
            existing = genre_to_super_genre.get(genre)
            if existing is not None and existing != super_genre:
                raise ValueError(
                    f"library-schema.yml: genre '{genre}' is listed under both "
                    f"'{existing}' and '{super_genre}'."
                )
            genre_to_super_genre[genre] = super_genre

    return genres, frozenset(genres), frozenset(genre_to_super_genre), genre_to_super_genre


def _build_schema(library_type, raw):
    """Build a LibrarySchema from one library's raw YAML mapping."""
    if not isinstance(raw, dict):
        raise ValueError(f"library-schema.yml: '{library_type}' section is not a mapping.")

    allowed_tags = list(raw.get('allowed_tags') or [])
    names, read_keys, multivalue_fields = _parse_catalog_fields(raw.get('catalog_fields') or [])
    field_column_map = {name: to_snake_case(name) for name in names}
    track_columns = ['audio_md5', 'path', 'last_seen'] + [field_column_map[n] for n in names]

    unique_tabs = {}
    for tab_title, tab_spec in (raw.get('unique_tabs') or {}).items():
        if isinstance(tab_spec, dict):
            combine = True
            tab_fields = list(tab_spec.get('combine') or [])
            if not tab_fields:
                raise ValueError(
                    f"library-schema.yml: unique_tabs '{tab_title}' has an empty "
                    "'combine' list."
                )
        else:
            combine = False
            tab_fields = list(tab_spec or [])
        for tab_field in tab_fields:
            if tab_field not in field_column_map:
                raise ValueError(
                    f"library-schema.yml: unique_tabs '{tab_title}' references "
                    f"'{tab_field}', which is not a catalog field for '{library_type}'."
                )
        unique_tabs[tab_title] = UniqueTab(
            fields=tab_fields,
            combine=combine,
            column=tab_fields[0] if tab_fields else '',
        )

    genres, super_genres, allowed_genres, genre_to_super_genre = _parse_genres(
        raw.get('genres'), library_type
    )

    return LibrarySchema(
        library_type=library_type,
        allowed_tags=allowed_tags,
        catalog_field_names=names,
        catalog_read_keys=read_keys,
        multivalue_fields=frozenset(multivalue_fields),
        field_column_map=field_column_map,
        track_columns=track_columns,
        unique_tabs=unique_tabs,
        genres=genres,
        super_genres=super_genres,
        allowed_genres=allowed_genres,
        genre_to_super_genre=genre_to_super_genre,
        allowed_groupings=frozenset(
            normalize_nfc(name) for name in (raw.get('groupings') or [])
        ),
        titlecase_exceptions={
            field: frozenset(normalize_nfc(value) for value in (values or []))
            for field, values in (raw.get('titlecase_exceptions') or {}).items()
        },
    )


def _load_all_schemas():
    """Read config/library-schema.yml and build a LibrarySchema for every library type."""
    try:
        with open(SCHEMA_FILE, 'r', encoding='utf-8') as handle:
            data = yaml.safe_load(handle)
    except FileNotFoundError:
        raise ValueError(f"Schema file not found: {SCHEMA_FILE}")

    if not isinstance(data, dict):
        raise ValueError(f"{SCHEMA_FILE} did not parse to a mapping.")

    schemas = {}
    for library_type in LIBRARY_TYPES:
        if library_type not in data:
            raise ValueError(f"{SCHEMA_FILE} is missing the '{library_type}' section.")
        schemas[library_type] = _build_schema(library_type, data[library_type])
    return schemas


_SCHEMAS = _load_all_schemas()


def get_schema(library_type):
    """
    Return the resolved LibrarySchema for a library type.

    Args:
        library_type (str): 'classical' or 'popular'.

    Returns:
        LibrarySchema: The resolved schema.

    Raises:
        ValueError: If library_type is not a known library type.
    """
    try:
        return _SCHEMAS[library_type]
    except KeyError:
        raise ValueError(
            f"Unknown library type: {library_type!r}. Expected one of {', '.join(LIBRARY_TYPES)}."
        )
