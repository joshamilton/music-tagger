################################################################################
### test_audio_backend.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for src/audio_backend.py: the raw-ID3 tag view of an MP3, ID3v2.4
### only saving, ID3v1 removal, and format detection.
###
### MP3 files here are built in a temporary folder from a fake MPEG frame, so no
### real audio fixture is needed: mutagen only cares about the tag bytes in
### front of the audio.
################################################################################

################################################################################
### Import packages
################################################################################

import hashlib

import mutagen.apev2
import mutagen.id3
import pytest

from src.audio_backend import (
    FLAC_FORMAT,
    MP3_FORMAT,
    POPULAR_FRAME_MAP,
    MP3Audio,
    MP3TagsAdapter,
    apev2_keys,
    detect_format,
    format_for_path,
    has_id3v1,
    id3_tag_problem,
    mp3_audio_md5,
    mp3_frame_range,
    TAG_APEV2,
    TAG_ID3V1,
    TAG_ID3V2,
    TAG_LYRICS3,
    find_tag_blocks,
    open_audio,
    remove_byte_range,
    strip_id3v1,
    truncate_at,
)
from src.disc_track import stage_disc_number, stage_track_number
from src.utils import get_all_tag_values, get_tag

################################################################################
### Builders
################################################################################

# A fake MPEG frame header, then filler. Stands in for the audio bytes.
FAKE_AUDIO = b'\xff\xfb\x90\x64' + b'\x00' * 400

POPULAR_TAGS = {
    'ARTIST': 'Oysterhead',
    'ALBUMARTIST': 'Oysterhead',
    'ALBUM': 'The Grand Pecking Order',
    'TITLE': 'Little Faces',
    'DATE': '2001',
    'GENRE': 'Rock',
    'TRACKNUMBER': '01',
    'DISCNUMBER': '1',
}


def _make_mp3(directory, name='01 - Little Faces.mp3', tags=None, v1=False):
    """
    Write a fake MP3 to directory. tags is a {popular tag: value} dict to
    store as an ID3v2 tag; v1 also writes an ID3v1 tag at the end of the file.
    """
    path = str(directory / name)
    with open(path, 'wb') as f:
        f.write(FAKE_AUDIO)
    if tags is not None:
        id3_tag = mutagen.id3.ID3()
        for tag_name, value in tags.items():
            frame_class = getattr(mutagen.id3, POPULAR_FRAME_MAP[tag_name])
            id3_tag.add(frame_class(encoding=3, text=[value]))
        id3_tag.save(path, v1=2 if v1 else 0, v2_version=3)
    return path


def _make_id3v1_only_mp3(directory, name='01 - Little Faces.mp3', title='Old Title', artist='Old Artist'):
    """Write a fake MP3 whose only tag is an ID3v1 footer (no ID3v2 header)."""
    path = str(directory / name)
    footer = (b'TAG' + title.encode().ljust(30, b'\x00') + artist.encode().ljust(30, b'\x00')
              + b'Old Album'.ljust(30, b'\x00') + b'1999' + b'\x00' * 29 + b'\x05' + b'\x11')
    assert len(footer) == 128
    with open(path, 'wb') as f:
        f.write(FAKE_AUDIO + footer)
    return path


def _last_128_start_with_tag(path):
    with open(path, 'rb') as f:
        data = f.read()
    return data[-128:][:3] == b'TAG'


def _audio_bytes(path):
    """The file's bytes after its ID3v2 tag and before any ID3v1 tag."""
    with open(path, 'rb') as f:
        data = f.read()
    try:
        start = mutagen.id3.ID3(path).size
    except mutagen.id3.ID3NoHeaderError:
        start = 0
    end = len(data) - 128 if data[-128:][:3] == b'TAG' else len(data)
    return data[start:end]

################################################################################
### MP3TagsAdapter
################################################################################

class TestMP3TagsAdapter:

    def test_round_trips_every_popular_tag(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        for name, value in POPULAR_TAGS.items():
            adapter[name] = value
        for name, value in POPULAR_TAGS.items():
            assert adapter[name] == [value]

    def test_frame_map_uses_the_expected_frames(self):
        id3_tag = mutagen.id3.ID3()
        adapter = MP3TagsAdapter(id3_tag)
        for name, value in POPULAR_TAGS.items():
            adapter[name] = value
        assert sorted(id3_tag.keys()) == sorted(POPULAR_FRAME_MAP.values())

    def test_names_are_matched_without_regard_to_case(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        adapter['DiscNumber'] = '2'
        assert adapter['discnumber'] == ['2']
        assert 'DISCNUMBER' in adapter

    def test_keys_lists_only_present_tags_in_upper_case(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        adapter['Artist'] = 'Yes'
        adapter['Album'] = 'Fragile'
        assert sorted(adapter.keys()) == ['ALBUM', 'ARTIST']

    def test_keys_ignores_frames_outside_the_popular_tags(self):
        id3_tag = mutagen.id3.ID3()
        id3_tag.add(mutagen.id3.TXXX(encoding=3, desc='replaygain_track_gain', text=['-6 dB']))
        id3_tag.add(mutagen.id3.COMM(encoding=3, lang='eng', desc='', text=['a comment']))
        id3_tag.add(mutagen.id3.APIC(encoding=3, mime='image/jpeg', type=3, desc='cover', data=b''))
        assert MP3TagsAdapter(id3_tag).keys() == []

    def test_date_comes_back_as_a_plain_string(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        adapter['DATE'] = '2001'
        value = adapter['DATE'][0]
        assert value == '2001'
        assert type(value) is str

    def test_a_list_value_is_stored_as_several_values(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        adapter['ARTIST'] = ['Bruford, Bill', 'Wakeman, Rick']
        assert adapter['ARTIST'] == ['Bruford, Bill', 'Wakeman, Rick']

    def test_setting_replaces_the_old_value(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        adapter['GENRE'] = 'Rock'
        adapter['GENRE'] = 'Jazz'
        assert adapter['GENRE'] == ['Jazz']

    @pytest.mark.parametrize('empty', ['', [], ['']])
    def test_an_empty_value_removes_the_tag(self, empty):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        adapter['GENRE'] = 'Rock'
        adapter['GENRE'] = empty
        assert 'GENRE' not in adapter

    def test_writing_a_name_outside_the_popular_tags_raises(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        with pytest.raises(KeyError):
            adapter['COMMENT'] = 'nope'
        with pytest.raises(KeyError):
            adapter['ALBUM ARTIST'] = 'nope'

    def test_reading_a_name_outside_the_popular_tags_is_just_missing(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        assert adapter.get('COMMENT') is None
        assert 'COMMENT' not in adapter

    def test_get_returns_default_when_missing(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        assert adapter.get('ARTIST') is None
        assert adapter.get('ARTIST', []) == []

    def test_reading_a_missing_tag_raises(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        with pytest.raises(KeyError):
            adapter['ARTIST']

    def test_delete_removes_only_that_tag(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        adapter['ARTIST'] = 'Yes'
        adapter['ALBUM'] = 'Fragile'
        del adapter['artist']
        assert adapter.keys() == ['ALBUM']

    def test_deleting_a_missing_tag_raises(self):
        adapter = MP3TagsAdapter(mutagen.id3.ID3())
        with pytest.raises(KeyError):
            del adapter['ARTIST']

################################################################################
### MP3Audio
################################################################################

class TestMP3Audio:

    def test_a_file_with_no_tag_has_no_tags(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path))
        assert audio.tags is None

    def test_setting_a_tag_on_an_untagged_file_starts_a_tag(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path))
        audio['ARTIST'] = 'Oysterhead'
        assert audio.tags['ARTIST'] == ['Oysterhead']

    def test_saved_tags_read_back_from_disk(self, tmp_path):
        path = _make_mp3(tmp_path)
        audio = MP3Audio(path)
        for name, value in POPULAR_TAGS.items():
            audio[name] = value
        audio.save()

        reloaded = MP3Audio(path)
        for name, value in POPULAR_TAGS.items():
            assert reloaded.tags[name] == [value]

    def test_save_writes_id3v2_4(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS)
        assert mutagen.id3.ID3(path).version == (2, 3, 0)

        audio = MP3Audio(path)
        audio['GENRE'] = 'Jazz'
        audio.save()

        assert mutagen.id3.ID3(path).version == (2, 4, 0)

    def test_save_removes_an_existing_id3v1_tag(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS, v1=True)
        assert _last_128_start_with_tag(path)

        audio = MP3Audio(path)
        audio['GENRE'] = 'Jazz'
        audio.save()

        assert not _last_128_start_with_tag(path)

    def test_save_never_adds_an_id3v1_tag(self, tmp_path):
        path = _make_mp3(tmp_path)
        audio = MP3Audio(path)
        audio['ARTIST'] = 'Oysterhead'
        audio.save()
        assert not _last_128_start_with_tag(path)

    def test_save_leaves_the_audio_bytes_alone(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS, v1=True)
        before = _audio_bytes(path)

        audio = MP3Audio(path)
        audio['TITLE'] = 'A Much Longer Title Than Before, To Force The Tag To Grow'
        audio.save()

        assert _audio_bytes(path) == before
        assert before == FAKE_AUDIO

    def test_delete_clears_every_frame_including_ones_the_view_hides(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS)
        audio = MP3Audio(path)
        audio._id3.add(mutagen.id3.TXXX(encoding=3, desc='replaygain_track_gain', text=['-6 dB']))
        audio._id3.add(mutagen.id3.APIC(encoding=3, mime='image/jpeg', type=3, desc='cover', data=b'x'))
        audio.save()

        audio = MP3Audio(path)
        audio.delete()
        audio['TITLE'] = 'Only This'
        audio.save()

        assert sorted(mutagen.id3.ID3(path).keys()) == ['TIT2']

    def test_delete_on_an_untagged_file_does_nothing(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path))
        audio.delete()
        assert audio.tags is None

    def test_indexing_reads_and_deletes_through_the_tags(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path, tags=POPULAR_TAGS))
        assert audio['ALBUM'] == ['The Grand Pecking Order']
        del audio['ALBUM']
        assert 'ALBUM' not in audio.tags

    def test_indexing_an_untagged_file_raises(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path))
        with pytest.raises(KeyError):
            audio['ALBUM']
        with pytest.raises(KeyError):
            del audio['ALBUM']

    def test_a_missing_file_raises(self, tmp_path):
        with pytest.raises(Exception):
            MP3Audio(str(tmp_path / 'missing.mp3'))

################################################################################
### Works with the shared tag helpers
################################################################################

class TestSharedHelpersOnAnMP3:

    def test_get_tag_reads_an_mp3(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path, tags=POPULAR_TAGS))
        assert get_tag(audio, 'ARTIST') == 'Oysterhead'
        assert get_tag(audio, 'Album') == 'The Grand Pecking Order'
        assert get_tag(audio, 'DATE') == '2001'

    def test_get_tag_is_none_for_a_missing_tag_and_an_untagged_file(self, tmp_path):
        tagged = MP3Audio(_make_mp3(tmp_path, tags={'ARTIST': 'Yes'}))
        assert get_tag(tagged, 'DISCNUMBER') is None
        untagged = MP3Audio(_make_mp3(tmp_path, name='02 - Other.mp3'))
        assert get_tag(untagged, 'ARTIST') is None

    def test_get_all_tag_values_joins_several_values(self, tmp_path):
        path = _make_mp3(tmp_path)
        audio = MP3Audio(path)
        audio['ARTIST'] = ['Bruford, Bill', 'Wakeman, Rick']
        audio.save()
        assert get_all_tag_values(MP3Audio(path), 'ARTIST') == 'Bruford, Bill; Wakeman, Rick'

    def test_stage_disc_number_sets_and_removes(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path))
        assert stage_disc_number(audio, '01') is True
        assert get_tag(audio, 'DiscNumber') == '01'
        assert stage_disc_number(audio, '01') is False
        assert stage_disc_number(audio, None) is True
        assert get_tag(audio, 'DiscNumber') is None

    def test_stage_track_number_sets(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path, tags={'TRACKNUMBER': '1'}))
        assert stage_track_number(audio, '01') is True
        assert get_tag(audio, 'TrackNumber') == '01'

################################################################################
### Format selection and opening
################################################################################

class TestFormatForPath:

    @pytest.mark.parametrize('name, expected', [
        ('01 - Song.flac', FLAC_FORMAT),
        ('01 - Song.FLAC', FLAC_FORMAT),
        ('01 - Song.mp3', MP3_FORMAT),
        ('01 - Song.MP3', MP3_FORMAT),
        ('cover.jpg', None),
        ('README.txt', None),
        ('no_extension', None),
    ])
    def test_judged_by_extension(self, name, expected):
        assert format_for_path(f'/lib/Album/{name}') == expected


class TestDetectFormat:

    def _touch(self, directory, names):
        directory.mkdir(parents=True, exist_ok=True)
        for name in names:
            (directory / name).write_bytes(b'')

    def test_a_folder_of_mp3s(self, tmp_path):
        self._touch(tmp_path / 'A' / 'Album', [f'{n:02d} - T.mp3' for n in range(1, 6)])
        assert detect_format(str(tmp_path)) == MP3_FORMAT

    def test_a_folder_of_flacs(self, tmp_path):
        self._touch(tmp_path / 'A' / 'Album', [f'{n:02d} - T.flac' for n in range(1, 6)])
        assert detect_format(str(tmp_path)) == FLAC_FORMAT

    def test_non_audio_files_are_not_counted(self, tmp_path):
        self._touch(tmp_path / 'A' / 'Album', ['a.mp3', 'cover.jpg', 'notes.txt', '.DS_Store'])
        assert detect_format(str(tmp_path)) == MP3_FORMAT

    def test_a_few_stray_files_of_the_other_format_are_tolerated(self, tmp_path):
        self._touch(tmp_path / 'A' / 'Album', [f'{n:02d} - T.mp3' for n in range(1, 61)] + ['stray.flac'])
        assert detect_format(str(tmp_path)) == MP3_FORMAT

    def test_a_real_mix_raises(self, tmp_path):
        self._touch(tmp_path / 'A' / 'Album', [f'{n:02d} - T.mp3' for n in range(1, 6)])
        self._touch(tmp_path / 'B' / 'Album', [f'{n:02d} - T.flac' for n in range(1, 6)])
        with pytest.raises(ValueError, match='mix of formats'):
            detect_format(str(tmp_path))

    def test_no_audio_raises(self, tmp_path):
        self._touch(tmp_path / 'A', ['cover.jpg'])
        with pytest.raises(ValueError, match='No FLAC or MP3 files'):
            detect_format(str(tmp_path))

    def test_synology_system_folders_are_skipped(self, tmp_path):
        self._touch(tmp_path / 'A' / 'Album', ['a.mp3'])
        self._touch(tmp_path / '@eaDir' / 'thumbs', [f'{n}.flac' for n in range(10)])
        assert detect_format(str(tmp_path)) == MP3_FORMAT


class TestOpenAudio:

    def test_mp3_extension_opens_an_mp3_audio(self, tmp_path):
        audio = open_audio(_make_mp3(tmp_path, tags=POPULAR_TAGS))
        assert isinstance(audio, MP3Audio)
        assert get_tag(audio, 'TITLE') == 'Little Faces'

    def test_explicit_format_overrides_the_extension(self, tmp_path):
        path = _make_mp3(tmp_path, name='track.bin', tags=POPULAR_TAGS)
        assert isinstance(open_audio(path, MP3_FORMAT), MP3Audio)

    def test_flac_extension_opens_a_flac(self, mocker):
        fake_flac = mocker.patch('src.audio_backend.NFCFLAC')
        result = open_audio('/lib/Album/01 - Song.flac')
        fake_flac.assert_called_once_with('/lib/Album/01 - Song.flac')
        assert result is fake_flac.return_value

    def test_unsupported_extension_raises(self):
        with pytest.raises(ValueError, match='not a .flac or .mp3'):
            open_audio('/lib/Album/cover.jpg')

################################################################################
### strip_id3v1
################################################################################

class TestStripId3v1:

    def test_removes_id3v1_and_keeps_id3v2(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS, v1=True)
        assert _last_128_start_with_tag(path)

        assert strip_id3v1(path) is None

        assert not _last_128_start_with_tag(path)
        assert get_tag(MP3Audio(path), 'TITLE') == 'Little Faces'
        assert _audio_bytes(path) == FAKE_AUDIO

    def test_a_file_without_id3v1_is_left_as_it_was(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS)
        with open(path, 'rb') as f:
            before = f.read()
        assert strip_id3v1(path) is None
        with open(path, 'rb') as f:
            assert f.read() == before

    def test_a_missing_file_returns_an_error_message(self, tmp_path):
        message = strip_id3v1(str(tmp_path / 'missing.mp3'))
        assert isinstance(message, str)
        assert 'missing.mp3' in message


################################################################################
### Reading the tag's version and frames, and finding an ID3v1 tag
################################################################################

class TestTagInspection:

    def test_version_and_frames_of_an_id3v2_3_file(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path, tags=POPULAR_TAGS))
        assert audio.id3_version == (2, 3, 0)
        assert sorted(audio.frame_ids) == sorted(POPULAR_FRAME_MAP.values())

    def test_frame_ids_include_frames_the_tag_view_hides(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path, tags=POPULAR_TAGS))
        audio._id3.add(mutagen.id3.TXXX(encoding=3, desc='x', text=['y']))
        assert 'TXXX:x' in audio.frame_ids
        assert audio.tags.keys() != []
        assert 'TXXX' not in ' '.join(audio.tags.keys())

    def test_an_id3v1_only_file_has_a_two_number_version(self, tmp_path):
        path = _make_id3v1_only_mp3(tmp_path)
        audio = MP3Audio(path)
        assert audio.id3_version == (1, 1)
        assert audio.tags['TITLE'] == ['Old Title']
        assert has_id3v1(path) is True

    def test_by_default_id3v1_values_fill_fields_missing_from_id3v2(self, tmp_path):
        path = _make_mp3(tmp_path, tags={'TITLE': 'New Title'})
        with open(path, 'ab') as f:
            f.write(open(_make_id3v1_only_mp3(tmp_path, name='v1.mp3'), 'rb').read()[-128:])
        assert MP3Audio(path).tags['ARTIST'] == ['Old Artist']

    def test_saving_an_id3v1_only_file_gives_id3v2_4_and_no_id3v1(self, tmp_path):
        path = _make_id3v1_only_mp3(tmp_path)
        audio = MP3Audio(path)
        audio['GENRE'] = 'Jazz'
        audio.save()
        assert MP3Audio(path).id3_version == (2, 4, 0)
        assert has_id3v1(path) is False

    def test_an_untagged_file_has_no_version_and_no_frames(self, tmp_path):
        audio = MP3Audio(_make_mp3(tmp_path))
        assert audio.id3_version is None
        assert audio.frame_ids == []

    def test_a_saved_file_reads_back_as_id3v2_4(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS)
        audio = MP3Audio(path)
        audio['GENRE'] = 'Jazz'
        audio.save()
        assert MP3Audio(path).id3_version == (2, 4, 0)

    def test_has_id3v1(self, tmp_path):
        assert has_id3v1(_make_mp3(tmp_path, tags=POPULAR_TAGS, v1=True)) is True
        assert has_id3v1(_make_mp3(tmp_path, name='b.mp3', tags=POPULAR_TAGS)) is False
        assert has_id3v1(_make_mp3(tmp_path, name='c.mp3')) is False

    def test_has_id3v1_is_false_for_a_missing_or_tiny_file(self, tmp_path):
        assert has_id3v1(str(tmp_path / 'missing.mp3')) is False
        tiny = tmp_path / 'tiny.mp3'
        tiny.write_bytes(b'TAG')
        assert has_id3v1(str(tiny)) is False

################################################################################
### mp3_frame_range / mp3_audio_md5
################################################################################

class TestMp3AudioMd5:

    def test_a_file_with_no_tags_hashes_every_byte(self, tmp_path):
        path = str(tmp_path / 'bare.mp3')
        with open(path, 'wb') as f:
            f.write(FAKE_AUDIO)
        assert mp3_frame_range(path) == (0, len(FAKE_AUDIO))
        assert mp3_audio_md5(path) == hashlib.md5(FAKE_AUDIO).hexdigest()

    def test_tags_are_left_out(self, tmp_path):
        # ID3v2 (with padding), APEv2 (with its header), and ID3v1 are all
        # outside the hashed bytes.
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS)
        ape = mutagen.apev2.APEv2()
        ape['REPLAYGAIN_TRACK_GAIN'] = '-3 dB'
        ape.save(path)
        with open(path, 'ab') as f:
            f.write(open(_make_id3v1_only_mp3(tmp_path, name='v1.mp3'), 'rb').read()[-128:])
        start, end = mp3_frame_range(path)
        assert open(path, 'rb').read()[start:end] == FAKE_AUDIO
        assert mp3_audio_md5(path) == hashlib.md5(FAKE_AUDIO).hexdigest()

    def test_tag_edits_do_not_change_the_checksum(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS)
        before = mp3_audio_md5(path)
        audio = MP3Audio(path)
        audio['TITLE'] = 'A much longer title than the one this track had before ' * 20
        audio.save()
        assert mp3_audio_md5(path) == before

    def test_different_audio_gives_a_different_checksum(self, tmp_path):
        first = _make_mp3(tmp_path, name='a.mp3', tags=POPULAR_TAGS)
        second = str(tmp_path / 'b.mp3')
        with open(second, 'wb') as f:
            f.write(FAKE_AUDIO[:-1] + b'\x01')
        assert mp3_audio_md5(first) != mp3_audio_md5(second)

    def test_an_id3v2_footer_is_left_out(self, tmp_path):
        # A hand-built ID3v2.4 tag with the footer flag: 10-byte header, a
        # 20-byte body, and a 10-byte footer, all before the audio.
        body = b'\x00' * 20
        header = b'ID3\x04\x00\x10' + bytes([0, 0, 0, len(body)])
        footer = b'3DI\x04\x00\x10' + bytes([0, 0, 0, len(body)])
        path = str(tmp_path / 'footer.mp3')
        with open(path, 'wb') as f:
            f.write(header + body + footer + FAKE_AUDIO)
        assert mp3_frame_range(path) == (40, 40 + len(FAKE_AUDIO))

    def test_tags_claiming_more_than_the_file_raise(self, tmp_path):
        path = str(tmp_path / 'broken.mp3')
        with open(path, 'wb') as f:
            f.write(b'ID3\x04\x00\x00' + bytes([0x7F, 0x7F, 0x7F, 0x7F]) + FAKE_AUDIO)
        with pytest.raises(ValueError, match="claim more bytes"):
            mp3_frame_range(path)

################################################################################
### apev2_keys / strip_apev2
################################################################################

class TestApev2:

    def _with_ape(self, path, items):
        ape = mutagen.apev2.APEv2()
        for key, value in items.items():
            ape[key] = value
        ape.save(path)
        return path

    def test_a_file_without_an_apev2_tag_gives_none(self, tmp_path):
        assert apev2_keys(_make_mp3(tmp_path, tags=POPULAR_TAGS)) is None

    def test_apev2_items_are_listed(self, tmp_path):
        path = self._with_ape(_make_mp3(tmp_path, tags=POPULAR_TAGS),
                              {'REPLAYGAIN_TRACK_GAIN': '-3 dB', 'MP3GAIN_MINMAX': '100,200'})
        assert apev2_keys(path) == ['MP3GAIN_MINMAX', 'REPLAYGAIN_TRACK_GAIN']


class TestTrailingTagsInEitherOrder:
    # mutagen adds a new APEv2 tag after an existing ID3v1 tag, so both
    # orders occur: [audio][APEv2][ID3v1] and [audio][ID3v1][APEv2].

    def _v1_then_ape(self, tmp_path):
        path = _make_mp3(tmp_path, tags=POPULAR_TAGS, v1=True)
        ape = mutagen.apev2.APEv2()
        ape['REPLAYGAIN_TRACK_GAIN'] = '-3 dB'
        ape.save(path)
        assert open(path, 'rb').read()[-32:][:8] == b'APETAGEX'
        return path

    def test_has_id3v1_sees_an_id3v1_tag_before_an_apev2_tag(self, tmp_path):
        assert has_id3v1(self._v1_then_ape(tmp_path)) is True

    def test_the_checksum_leaves_out_both(self, tmp_path):
        path = self._v1_then_ape(tmp_path)
        start, end = mp3_frame_range(path)
        assert open(path, 'rb').read()[start:end] == FAKE_AUDIO


################################################################################
### find_tag_blocks / truncate_at / remove_byte_range
################################################################################

def _ape_block(items=None):
    """The bytes of an APEv2 tag (header and footer), as mutagen writes it."""
    import tempfile, os
    with tempfile.NamedTemporaryFile(delete=False) as handle:
        name = handle.name
    try:
        ape = mutagen.apev2.APEv2()
        for key, value in (items or {'REPLAYGAIN_TRACK_GAIN': '-3 dB'}).items():
            ape[key] = value
        ape.save(name)
        return open(name, 'rb').read()
    finally:
        os.remove(name)


def _id3v2_block(appended=False):
    """The bytes of a small ID3v2.4 tag; appended=True adds the '3DI' footer."""
    body = b'\x03x'  # UTF-8 text encoding, then the text
    frame = b'TIT2' + bytes([0, 0, 0, len(body)]) + b'\x00\x00' + body
    flags = 0x10 if appended else 0x00
    size = bytes([0, 0, 0, len(frame)])
    block = b'ID3\x04\x00' + bytes([flags]) + size + frame
    if appended:
        block += b'3DI\x04\x00' + bytes([flags]) + size
    return block


from tests.conftest import lyrics3v2_block as _lyrics3v2_block


LYRICS3V1_BLOCK = b'LYRICSBEGIN' + b'[00:01]la la la' + b'LYRICSEND'
ID3V1_BLOCK = b'TAG' + b'\x00' * 125


class TestFindTagBlocks:

    def _write(self, tmp_path, *parts):
        path = str(tmp_path / 'x.mp3')
        with open(path, 'wb') as f:
            f.write(b''.join(parts))
        return path

    def test_a_file_with_no_tags(self, tmp_path):
        layout = find_tag_blocks(self._write(tmp_path, FAKE_AUDIO))
        assert layout.kinds() == []
        assert (layout.audio_start, layout.audio_end) == (0, len(FAKE_AUDIO))

    @pytest.mark.parametrize('order', [
        ('APEv2', 'ID3v1'),
        ('ID3v1', 'APEv2'),
        ('Lyrics3', 'ID3v1'),
        ('APEv2', 'Lyrics3', 'ID3v1'),
        ('ID3v1', 'APEv2', 'Lyrics3'),
        ('ID3v2', 'APEv2', 'ID3v1'),
    ])
    def test_trailing_tags_in_any_order(self, tmp_path, order):
        blocks = {'APEv2': _ape_block(), 'ID3v1': ID3V1_BLOCK, 'Lyrics3': _lyrics3v2_block(),
                  'ID3v2': _id3v2_block(appended=True)}
        front = _id3v2_block()
        path = self._write(tmp_path, front, FAKE_AUDIO, *(blocks[kind] for kind in order))
        layout = find_tag_blocks(path)
        assert [block.kind for block in layout.trailing] == list(order)
        assert [block.kind for block in layout.leading] == [TAG_ID3V2]
        assert open(path, 'rb').read()[layout.audio_start:layout.audio_end] == FAKE_AUDIO

    def test_a_lyrics3_version_1_tag(self, tmp_path):
        path = self._write(tmp_path, FAKE_AUDIO, LYRICS3V1_BLOCK, ID3V1_BLOCK)
        assert [block.kind for block in find_tag_blocks(path).trailing] == [TAG_LYRICS3, TAG_ID3V1]

    def test_stacked_id3v2_tags_at_the_front(self, tmp_path):
        path = self._write(tmp_path, _id3v2_block(), _id3v2_block(), FAKE_AUDIO)
        layout = find_tag_blocks(path)
        assert layout.kinds() == [TAG_ID3V2, TAG_ID3V2]
        assert open(path, 'rb').read()[layout.audio_start:layout.audio_end] == FAKE_AUDIO

    def test_the_tail_of_an_apev2_footer_is_not_an_id3v1_tag(self, tmp_path):
        # An APEv2 footer is 'APETAGEX...'; a block whose 'TAG' lands exactly
        # 128 bytes from the end must not be read as ID3v1.
        path = self._write(tmp_path, FAKE_AUDIO, b'APE', b'TAG' + b'\x00' * 125)
        assert find_tag_blocks(path).kinds() == []

    def test_an_apev2_size_running_past_the_audio_raises(self, tmp_path):
        footer = bytearray(_ape_block()[-32:])
        footer[12:16] = (10 ** 6).to_bytes(4, 'little')
        path = self._write(tmp_path, FAKE_AUDIO, bytes(footer))
        with pytest.raises(ValueError, match="claim more bytes"):
            find_tag_blocks(path)

    def test_has_id3v1_sees_it_in_any_position(self, tmp_path):
        path = self._write(tmp_path, FAKE_AUDIO, ID3V1_BLOCK, _lyrics3v2_block(), _ape_block())
        assert has_id3v1(path) is True


class TestRemovingBytes:

    def test_truncate_at_keeps_only_the_start(self, tmp_path):
        path = str(tmp_path / 'x.bin')
        open(path, 'wb').write(b'0123456789')
        assert truncate_at(path, 4) is None
        assert open(path, 'rb').read() == b'0123'

    def test_remove_byte_range_moves_the_rest_down(self, tmp_path):
        path = str(tmp_path / 'x.bin')
        open(path, 'wb').write(b'AAAA' + b'BBBB' + b'C' * 5000)
        assert remove_byte_range(path, 4, 8) is None
        assert open(path, 'rb').read() == b'AAAA' + b'C' * 5000

    def test_errors_are_returned_not_raised(self, tmp_path):
        missing = str(tmp_path / 'missing.bin')
        assert 'could not remove' in truncate_at(missing, 0)
        assert 'could not remove' in remove_byte_range(missing, 0, 1)

################################################################################
### id3_tag_problem
################################################################################

def test_id3_tag_problem_names_each_break_of_the_id3v24_rule(tmp_path):
    from tests.conftest import POPULAR_FRAMES, make_flac, make_mp3

    cases = {
        'clean.mp3': ({}, None),
        'v23.mp3': ({'v2_version': 3}, 'ID3v2.3 tag'),
        'v1.mp3': ({'v1': True}, 'ID3v1 tag'),
        'both.mp3': ({'v2_version': 3, 'v1': True}, 'ID3v2.3 tag, ID3v1 tag'),
    }
    for name, (kwargs, expected) in cases.items():
        path = make_mp3(tmp_path / name, POPULAR_FRAMES, **kwargs)
        assert id3_tag_problem(MP3Audio(path)) == expected, name

    v1_only = make_mp3(tmp_path / 'v1only.mp3', None, v1=True)
    assert id3_tag_problem(MP3Audio(v1_only)) == 'ID3v1 tag only'
    untagged = make_mp3(tmp_path / 'untagged.mp3', None)
    assert id3_tag_problem(MP3Audio(untagged)) is None
    flac = make_flac(tmp_path / 'track.flac')
    assert id3_tag_problem(open_audio(flac)) is None


def test_saving_fixes_every_id3_tag_problem(tmp_path):
    from tests.conftest import POPULAR_FRAMES, make_mp3

    for name, kwargs in (('v23.mp3', {'v2_version': 3, 'v1': True}), ('v1only.mp3', {'v1': True})):
        frames = None if name == 'v1only.mp3' else POPULAR_FRAMES
        path = make_mp3(tmp_path / name, frames, **kwargs)
        MP3Audio(path).save()
        assert id3_tag_problem(MP3Audio(path)) is None, name
