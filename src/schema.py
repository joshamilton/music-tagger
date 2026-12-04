################################################################################
### schema.py
### Copyright (c) 2026, Joshua J Hamilton
### Per-library tag and field schema, loaded once from config/library-schema.yml.
### This is the single source of truth for the field lists that cleanup, read,
### catalog, and standardize need. Each command picks its schema with the
### --library-type flag. The same file says which files each copy of a library
### (lossless or lossy, picked with --library-format) may hold.
################################################################################

################################################################################
### Import packages
################################################################################

import os
from dataclasses import dataclass
from typing import Any, Optional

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

def to_snake_case(name: str) -> str:
    """
    Convert a display-style tag name to a snake_case database column name.

    Args:
        name: Tag display name, e.g. 'Year Recorded' or 'Catalog #'.

    Returns:
        snake_case column name, e.g. 'year_recorded' or 'catalog_number'.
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
        fields: Catalog display names the tab draws on.
        combine: False -> one row per distinct tuple of `fields` (the
            classical 'Unique Works' shape; a single-field list gives a
            one-column list of that field's distinct values). True -> pool
            every distinct value of every field in `fields` into one deduped,
            sorted column.
        column: Header for the pooled column when `combine` is True
            (the first name in `fields`).
    """
    fields: list[str]
    combine: bool
    column: str


@dataclass(frozen=True)
class LibraryFormat:
    """
    One copy of a library (lossless or lossy), and the files its album
    folders may hold.

    Attributes:
        name: 'lossless' or 'lossy', as given with --library-format.
        audio_extension: The extension of the copy's audio files,
            lowercase, with the leading dot ('.flac' or '.mp3').
        allowed_extensions: Lowercase extensions, with the leading dot,
            of the files an album folder may hold.
        allowed_filenames: Exact file names an album folder may also hold,
            whatever their extension.
    """
    name: str
    audio_extension: str
    allowed_extensions: frozenset[str]
    allowed_filenames: frozenset[str]

    def is_allowed_file(self, name: str) -> bool:
        """
        Whether an album folder in this copy of the library may keep a file.
        The extension is matched in any case; a file name must match exactly.

        Args:
            name: A file name, without its folder.

        Returns:
            True if the file may stay, False if it is to be deleted.
        """
        return (
            os.path.splitext(name)[1].lower() in self.allowed_extensions
            or name in self.allowed_filenames
        )


@dataclass
class LibrarySchema:
    """
    Resolved tag/field schema for one library type.

    Attributes:
        library_type: 'classical' or 'popular'.
        allowed_tags: Tag keys cleanup keeps; also the read-mode
            spreadsheet columns.
        catalog_field_names: Catalog columns, in display order.
        catalog_read_keys: Display name -> list of Vorbis keys to read
            for that field (first non-empty wins, matched case-insensitively).
        multivalue_fields: Display names whose tag may hold more
            than one value; catalog keeps every value, joined with '; '.
        field_column_map: Display name -> snake_case column name.
        track_columns: ['audio_md5', 'path', 'last_seen'] followed by the
            snake_case catalog columns, in order.
        unique_tabs: XLSX summary tab title -> UniqueTab describing how
            to build it.
        genres: Super-Genre folder name -> frozenset of allowed Genre
            names. Empty for classical.
        super_genres: The Super-Genre folder names (genres' keys).
        allowed_genres: Every allowed Genre name, across all
            Super-Genres.
        genre_to_super_genre: Genre name -> the one Super-Genre it
            belongs to.
        allowed_groupings: Allowed Grouping folder names (the
            folder directly under Artist). Empty for classical.
        titlecase_exceptions: Tag field name (e.g. 'artist') ->
            frozenset of values TitleCase must leave untouched. Empty for
            classical, which has no TitleCase step.
        library_formats: Names of the copies this library type has
            ('lossless', 'lossy'), in the order the schema file lists them.
            One name means --library-format defaults to it; more than one
            means the flag is required.
    """
    library_type: str
    allowed_tags: list[str]
    catalog_field_names: list[str]
    catalog_read_keys: dict[str, list[str]]
    multivalue_fields: frozenset[str]
    field_column_map: dict[str, str]
    track_columns: list[str]
    unique_tabs: dict[str, UniqueTab]
    genres: dict[str, frozenset[str]]
    super_genres: frozenset[str]
    allowed_genres: frozenset[str]
    genre_to_super_genre: dict[str, str]
    allowed_groupings: frozenset[str]
    titlecase_exceptions: dict[str, frozenset[str]]
    library_formats: tuple[str, ...]


def _parse_library_formats(raw_formats: Any) -> dict[str, LibraryFormat]:
    """
    Parse the top-level library_formats mapping (copy name -> its audio
    extension and allowed files) from raw YAML.

    Args:
        raw_formats: The raw YAML mapping, or None.

    Returns:
        Copy name -> its LibraryFormat.

    Raises:
        ValueError: If the section is missing or malformed: an entry that
            is not a mapping, an extension without a leading dot, an empty
            allowed_extensions list, or an audio_extension that is not
            among the allowed extensions.
    """
    if not raw_formats or not isinstance(raw_formats, dict):
        raise ValueError("library-schema.yml: 'library_formats' is missing or not a mapping.")

    formats = {}
    for name, entry in raw_formats.items():
        where = f"library-schema.yml: library_formats '{name}'"
        if not isinstance(entry, dict):
            raise ValueError(f"{where} is not a mapping.")
        audio_extension = str(entry.get('audio_extension') or '').lower()
        allowed_extensions = frozenset(str(ext).lower() for ext in (entry.get('allowed_extensions') or []))
        if not allowed_extensions:
            raise ValueError(f"{where} has no allowed_extensions.")
        for extension in allowed_extensions | {audio_extension}:
            if not extension.startswith('.') or len(extension) < 2:
                raise ValueError(f"{where}: {extension!r} is not a file extension with a leading dot.")
        if audio_extension not in allowed_extensions:
            raise ValueError(
                f"{where}: audio_extension {audio_extension!r} is not in allowed_extensions."
            )
        formats[name] = LibraryFormat(
            name=name,
            audio_extension=audio_extension,
            allowed_extensions=allowed_extensions,
            allowed_filenames=frozenset(str(filename) for filename in (entry.get('allowed_filenames') or [])),
        )
    return formats


def _parse_catalog_fields(
    raw_fields: list[Any],
) -> tuple[list[str], dict[str, list[str]], set[str]]:
    """
    Parse a catalog_fields list of strings and/or {name, keys, multivalue} maps.

    Args:
        raw_fields: The raw YAML list.

    Returns:
        (names, read_keys, multivalue_fields)

    Raises:
        ValueError: If an entry is neither a string nor a mapping with a name.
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


def _parse_genres(
    raw_genres: Any, library_type: str
) -> tuple[dict[str, frozenset[str]], frozenset[str], frozenset[str], dict[str, str]]:
    """
    Parse a genres mapping (Super-Genre folder name -> list of allowed Genre
    names) from raw YAML.

    Args:
        raw_genres: The raw YAML mapping, or None.
        library_type: Library type, used in error messages.

    Returns:
        (genres, super_genres, allowed_genres, genre_to_super_genre).
        genres maps Super-Genre name -> frozenset of Genre names;
        super_genres is genres' keys; allowed_genres is every Genre name,
        across all Super-Genres; genre_to_super_genre maps Genre name ->
        its one Super-Genre.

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


def _build_schema(library_type: str, raw: Any) -> LibrarySchema:
    """
    Build a LibrarySchema from one library's raw YAML mapping.

    Args:
        library_type: 'classical' or 'popular'.
        raw: That library's section of the schema file.

    Returns:
        The resolved schema.

    Raises:
        ValueError: If the section is malformed.
    """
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
        library_formats=tuple(raw.get('library_formats') or []),
    )


def _build_all_schemas(data: Any) -> tuple[dict[str, LibrarySchema], dict[str, LibraryFormat]]:
    """
    Build every library type's LibrarySchema, and every LibraryFormat, from
    the parsed schema file.

    Args:
        data: The whole schema file, as parsed YAML.

    Returns:
        (schemas, formats): library type -> its schema, and copy name
        ('lossless', 'lossy') -> its LibraryFormat.

    Raises:
        ValueError: If a section is missing or malformed, or a library type
            lists no copies, or a copy that library_formats does not define.
    """
    if not isinstance(data, dict):
        raise ValueError(f"{SCHEMA_FILE} did not parse to a mapping.")

    formats = _parse_library_formats(data.get('library_formats'))
    schemas = {}
    for library_type in LIBRARY_TYPES:
        if library_type not in data:
            raise ValueError(f"{SCHEMA_FILE} is missing the '{library_type}' section.")
        schema = _build_schema(library_type, data[library_type])
        if not schema.library_formats:
            raise ValueError(f"library-schema.yml: '{library_type}' lists no library_formats.")
        for name in schema.library_formats:
            if name not in formats:
                raise ValueError(
                    f"library-schema.yml: '{library_type}' lists library format '{name}', "
                    f"which the top-level library_formats section does not define."
                )
        schemas[library_type] = schema
    return schemas, formats


def _load_all_schemas() -> tuple[dict[str, LibrarySchema], dict[str, LibraryFormat]]:
    """
    Read config/library-schema.yml and build a LibrarySchema for every
    library type, and a LibraryFormat for every copy of a library.

    Returns:
        (schemas, formats); see _build_all_schemas.

    Raises:
        ValueError: If the file is missing or malformed.
    """
    try:
        with open(SCHEMA_FILE, 'r', encoding='utf-8') as handle:
            data = yaml.safe_load(handle)
    except FileNotFoundError:
        raise ValueError(f"Schema file not found: {SCHEMA_FILE}")
    return _build_all_schemas(data)


_SCHEMAS, _LIBRARY_FORMATS = _load_all_schemas()


def get_schema(library_type: str) -> LibrarySchema:
    """
    Return the resolved LibrarySchema for a library type.

    Args:
        library_type: 'classical' or 'popular'.

    Returns:
        The resolved schema.

    Raises:
        ValueError: If library_type is not a known library type.
    """
    try:
        return _SCHEMAS[library_type]
    except KeyError:
        raise ValueError(
            f"Unknown library type: {library_type!r}. Expected one of {', '.join(LIBRARY_TYPES)}."
        )


def library_format_names() -> list[str]:
    """
    Return the names of every copy of a library the schema file defines.

    Returns:
        The names, in file order, e.g. ['lossless', 'lossy'].
    """
    return list(_LIBRARY_FORMATS)


def get_library_format(name: str) -> LibraryFormat:
    """
    Return the LibraryFormat for a name given with --library-format.

    Args:
        name: 'lossless' or 'lossy'.

    Returns:
        That copy's LibraryFormat.

    Raises:
        ValueError: If name is not a copy the schema file defines.
    """
    try:
        return _LIBRARY_FORMATS[name]
    except KeyError:
        raise ValueError(
            f"Unknown --library-format {name!r}. Expected one of {', '.join(_LIBRARY_FORMATS)}."
        ) from None


def resolve_library_format(library_type: str, name: Optional[str]) -> LibraryFormat:
    """
    Pick the copy of a library a command works on, from --library-type and
    --library-format. Each library type lists its copies in
    config/library-schema.yml. A type with one copy (classical: lossless)
    uses it when no name is given. A type with more than one (popular:
    lossless and lossy) needs a name, because a wrong guess would delete
    the library's audio files.

    Args:
        library_type: 'classical' or 'popular'.
        name: The --library-format value, or None if it was not given.

    Returns:
        The chosen copy's LibraryFormat.

    Raises:
        ValueError: If name is None and the library type has more than one
            copy, or name is a copy the library type does not have.
    """
    allowed = get_schema(library_type).library_formats
    if name is None:
        if len(allowed) > 1:
            raise ValueError(
                f"--library-format is required with --library-type {library_type} "
                f"({' or '.join(allowed)})."
            )
        name = allowed[0]
    elif name not in allowed:
        raise ValueError(
            f"--library-type {library_type} supports only --library-format "
            f"{' or '.join(allowed)}."
        )
    return get_library_format(name)

