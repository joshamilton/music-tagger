################################################################################
### test_schema.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import pytest

from src.audio_backend import FORMATS
from src.schema import (
    _build_all_schemas,
    _build_schema,
    _parse_library_formats,
    get_library_format,
    get_schema,
    library_format_names,
    resolve_library_format,
    to_snake_case,
)

################################################################################
### to_snake_case
################################################################################

@pytest.mark.parametrize('display_name, expected', [
    ('Composer', 'composer'),
    ('Year Recorded', 'year_recorded'),
    ('Catalog #', 'catalog_number'),
    ('DiscNumber', 'disc_number'),
    ('Album Artist', 'album_artist'),
    ('Track Number', 'track_number'),
])
def test_to_snake_case(display_name, expected):
    assert to_snake_case(display_name) == expected

################################################################################
### get_schema
################################################################################

def test_get_schema_unknown_type_raises():
    with pytest.raises(ValueError, match="Unknown library type"):
        get_schema('jazz')

def test_classical_schema_fields():
    schema = get_schema('classical')
    assert schema.library_type == 'classical'
    assert schema.catalog_field_names[0] == 'Composer'
    assert 'track transition duration' in schema.allowed_tags
    assert schema.track_columns[:4] == ['audio_md5', 'path', 'last_seen', 'composer']
    assert list(schema.unique_tabs) == ['Unique Works']
    assert schema.unique_tabs['Unique Works'].combine is False
    assert schema.unique_tabs['Unique Works'].fields[0] == 'Composer'
    assert schema.multivalue_fields == frozenset({'Composer'})
    assert schema.genres == {}
    assert schema.super_genres == frozenset()
    assert schema.allowed_genres == frozenset()
    assert schema.genre_to_super_genre == {}
    # classical read keys are just the display name
    assert schema.catalog_read_keys['Year Recorded'] == ['Year Recorded']

def test_popular_schema_fields():
    schema = get_schema('popular')
    assert schema.library_type == 'popular'
    assert schema.allowed_tags == [
        'ARTIST', 'ALBUM', 'TITLE', 'DATE', 'GENRE', 'TRACKNUMBER',
        'DISCNUMBER', 'ALBUMARTIST',
    ]
    assert schema.catalog_field_names == [
        'Artist', 'Album Artist', 'Album', 'Title', 'Date', 'Genre',
        'Track Number', 'Disc Number',
    ]
    assert schema.track_columns == [
        'audio_md5', 'path', 'last_seen', 'artist', 'album_artist', 'album',
        'title', 'date', 'genre', 'track_number', 'disc_number',
    ]
    # the display name differs from the on-disk Vorbis key here
    assert schema.catalog_read_keys['Album Artist'] == ['ALBUMARTIST', 'ALBUM ARTIST']
    assert schema.catalog_read_keys['Track Number'] == ['TRACKNUMBER']
    # the popular ARTIST tag can hold more than one value
    assert schema.multivalue_fields == frozenset({'Artist'})
    assert list(schema.unique_tabs) == [
        'Unique Genres', 'Unique Artists', 'Unique Dates', 'Unique Albums',
        'Unique Titles',
    ]
    assert schema.unique_tabs['Unique Genres'].fields == ['Genre']
    assert schema.unique_tabs['Unique Genres'].combine is False
    # Unique Artists pools the ARTIST and ALBUMARTIST tags into one column
    assert schema.unique_tabs['Unique Artists'].fields == ['Artist', 'Album Artist']
    assert schema.unique_tabs['Unique Artists'].combine is True
    assert schema.unique_tabs['Unique Artists'].column == 'Artist'

def test_build_schema_combine_unique_tab():
    raw = {
        'catalog_fields': ['Artist', 'Album Artist'],
        'unique_tabs': {'Unique Artists': {'combine': ['Artist', 'Album Artist']}},
    }
    tab = _build_schema('popular', raw).unique_tabs['Unique Artists']
    assert tab.combine is True
    assert tab.fields == ['Artist', 'Album Artist']
    assert tab.column == 'Artist'

def test_build_schema_empty_combine_list_raises():
    raw = {
        'catalog_fields': ['Artist'],
        'unique_tabs': {'Unique Artists': {'combine': []}},
    }
    with pytest.raises(ValueError, match="empty 'combine' list"):
        _build_schema('popular', raw)

def test_build_schema_unique_tab_unknown_field_raises():
    raw = {
        'catalog_fields': ['Artist'],
        'unique_tabs': {'Bad': ['Nope']},
    }
    with pytest.raises(ValueError, match="not a catalog field"):
        _build_schema('popular', raw)

################################################################################
### genres (popular)
################################################################################

def test_popular_schema_genres():
    schema = get_schema('popular')
    assert schema.super_genres == frozenset(schema.genres)
    assert len(schema.super_genres) == 10
    assert 'Jazz' in schema.super_genres
    assert 'Bebop' in schema.genres['Jazz']
    assert schema.genre_to_super_genre['Bebop'] == 'Jazz'
    assert 'Bebop' in schema.allowed_genres
    # every genre resolves to exactly the super-genre that lists it
    for super_genre, genre_set in schema.genres.items():
        for genre in genre_set:
            assert schema.genre_to_super_genre[genre] == super_genre

def test_build_schema_genre_under_two_super_genres_raises():
    raw = {'genres': {'A': ['Shared', 'X'], 'B': ['Shared', 'Y']}}
    with pytest.raises(ValueError, match="listed under both"):
        _build_schema('popular', raw)

def test_build_schema_genres_entry_not_a_list_raises():
    raw = {'genres': {'A': 'not-a-list'}}
    with pytest.raises(ValueError, match="not a non-empty list"):
        _build_schema('popular', raw)

def test_build_schema_no_genres_key_gives_empty_genre_maps():
    schema = _build_schema('popular', {})
    assert schema.genres == {}
    assert schema.super_genres == frozenset()
    assert schema.allowed_genres == frozenset()
    assert schema.genre_to_super_genre == {}

################################################################################
### groupings (popular)
################################################################################

def test_popular_schema_allowed_groupings():
    schema = get_schema('popular')
    assert schema.allowed_groupings == frozenset({'Box Set', 'Compilation', 'Live', 'Studio'})

def test_classical_schema_has_no_allowed_groupings():
    schema = get_schema('classical')
    assert schema.allowed_groupings == frozenset()

def test_build_schema_no_groupings_key_gives_empty_allowed_groupings():
    schema = _build_schema('popular', {})
    assert schema.allowed_groupings == frozenset()

################################################################################
### library_formats
################################################################################

LOSSLESS_ENTRY = {
    'audio_extension': '.flac',
    'allowed_extensions': ['.flac', '.cue', '.log', '.pdf'],
    'allowed_filenames': ['README.txt', 'Setlist Info.txt'],
}

@pytest.mark.parametrize('name', [
    '01 - A.flac', 'B.FLAC', 'Album.cue', 'Album.log', 'Scans.pdf', 'README.txt', 'Setlist Info.txt',
])
def test_lossless_allows(name):
    assert get_library_format('lossless').is_allowed_file(name) is True

@pytest.mark.parametrize('name', [
    '01 - A.mp3', 'cover.jpg', '.DS_Store', 'notes.txt', 'readme.txt', 'x.m3u', 'catalog-popular.db',
])
def test_lossless_does_not_allow(name):
    assert get_library_format('lossless').is_allowed_file(name) is False

@pytest.mark.parametrize('name', ['01 - A.mp3', 'B.MP3', 'Scans.pdf', 'README.txt', 'Setlist Info.txt'])
def test_lossy_allows(name):
    assert get_library_format('lossy').is_allowed_file(name) is True

@pytest.mark.parametrize('name', [
    '01 - A.flac', 'Album.cue', 'Album.log', 'cover.jpg', '.DS_Store', 'notes.txt', 'readme.txt', 'Thumbs.db',
])
def test_lossy_does_not_allow(name):
    assert get_library_format('lossy').is_allowed_file(name) is False

def test_library_format_audio_extensions_are_ones_the_tool_can_open():
    extensions = {fmt.extension for fmt in FORMATS.values()}
    for name in library_format_names():
        assert get_library_format(name).audio_extension in extensions

def test_library_format_names():
    assert library_format_names() == ['lossless', 'lossy']

def test_get_library_format_unknown_name_raises():
    with pytest.raises(ValueError, match="Unknown --library-format 'mp3'"):
        get_library_format('mp3')

def test_library_types_list_their_copies():
    assert get_schema('classical').library_formats == ('lossless',)
    assert get_schema('popular').library_formats == ('lossless', 'lossy')

def test_parse_library_formats_lowercases_extensions():
    entry = dict(LOSSLESS_ENTRY, audio_extension='.FLAC', allowed_extensions=['.FLAC', '.Cue'])
    fmt = _parse_library_formats({'lossless': entry})['lossless']
    assert fmt.audio_extension == '.flac'
    assert fmt.allowed_extensions == frozenset({'.flac', '.cue'})

def test_parse_library_formats_missing_section_raises():
    with pytest.raises(ValueError, match="'library_formats' is missing"):
        _parse_library_formats(None)

def test_parse_library_formats_audio_extension_not_allowed_raises():
    entry = dict(LOSSLESS_ENTRY, audio_extension='.mp3')
    with pytest.raises(ValueError, match="audio_extension '.mp3' is not in allowed_extensions"):
        _parse_library_formats({'lossless': entry})

def test_parse_library_formats_extension_without_dot_raises():
    entry = dict(LOSSLESS_ENTRY, allowed_extensions=['.flac', 'pdf'])
    with pytest.raises(ValueError, match="'pdf' is not a file extension with a leading dot"):
        _parse_library_formats({'lossless': entry})

def test_parse_library_formats_empty_extensions_raises():
    entry = dict(LOSSLESS_ENTRY, allowed_extensions=[])
    with pytest.raises(ValueError, match="has no allowed_extensions"):
        _parse_library_formats({'lossless': entry})

def test_build_all_schemas_unknown_library_format_raises():
    data = {
        'library_formats': {'lossless': LOSSLESS_ENTRY},
        'classical': {'library_formats': ['lossless']},
        'popular': {'library_formats': ['lossless', 'lossy']},
    }
    with pytest.raises(ValueError, match="'popular' lists library format 'lossy'"):
        _build_all_schemas(data)

def test_build_all_schemas_type_without_library_formats_raises():
    data = {
        'library_formats': {'lossless': LOSSLESS_ENTRY},
        'classical': {'library_formats': ['lossless']},
        'popular': {},
    }
    with pytest.raises(ValueError, match="'popular' lists no library_formats"):
        _build_all_schemas(data)

def test_resolve_library_format_classical_defaults_to_lossless():
    assert resolve_library_format('classical', None).name == 'lossless'

def test_resolve_library_format_popular_takes_the_named_copy():
    assert resolve_library_format('popular', 'lossy').name == 'lossy'
    assert resolve_library_format('popular', 'lossless').name == 'lossless'

def test_resolve_library_format_popular_needs_a_name():
    with pytest.raises(ValueError, match="--library-format is required with --library-type popular"):
        resolve_library_format('popular', None)

def test_resolve_library_format_classical_refuses_lossy():
    with pytest.raises(ValueError, match="--library-type classical supports only --library-format lossless"):
        resolve_library_format('classical', 'lossy')
