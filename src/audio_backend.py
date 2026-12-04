################################################################################
### audio_backend.py
### Copyright (c) 2026, Joshua J Hamilton
### Lets the rest of the tool open a FLAC or an MP3 file and treat the two the
### same way. open_audio() returns a plain mutagen FLAC for a .flac file, and
### an MP3Audio for a .mp3 file. MP3Audio holds a raw mutagen.id3.ID3 tag
### (never mutagen.easyid3) and answers to the same tag names the popular library
### already uses for FLAC (ARTIST, ALBUM, ...), so utils.get_tag(),
### disc_track.py, tag_normalize.py, and standardize_popular.py work on an MP3
### without changes.
###
### MP3 rules enforced here:
###   - Tags are always saved as ID3v2.4.
###   - ID3v1 is never written, and is removed from a file whenever it is saved.
###   - Only the tags in POPULAR_FRAME_MAP can be written to an MP3.
###
### find_tag_blocks() finds every tag block attached to an audio file, whatever
### its order: ID3v2 tags at the front, and ID3v1, APEv2, Lyrics3, and appended
### ID3v2 tags at the end. cleanup uses it to remove tags that are not allowed
### (on a FLAC, anything but its own Vorbis comments). mp3_audio_md5() uses it
### to give an MP3 an identity that tag edits do not change: the MD5 of its
### audio bytes, with every tag left out.
################################################################################

################################################################################
### Import packages
################################################################################

import hashlib
import os
import struct
from dataclasses import dataclass
from typing import Any, BinaryIO, Optional, Union

import mutagen.apev2
import mutagen.id3
from mutagen import MutagenError
from mutagen.flac import FLAC

from utils import nfc_values, prune_excluded_dirs

################################################################################
### Constants
################################################################################

ID3_V2_VERSION = 4

# An ID3v1 tag is always the last 128 bytes of the file.
ID3V1_SIZE = 128

# Names of the kinds of tag block find_tag_blocks() finds.
TAG_ID3V2 = 'ID3v2'
TAG_ID3V1 = 'ID3v1'
TAG_APEV2 = 'APEv2'
TAG_LYRICS3 = 'Lyrics3'

# An ID3v2 tag starts with a 10-byte header ('ID3', version, flags, size),
# and may end with a 10-byte footer ('3DI', same fields), flagged in the
# header. A tag appended at the end of a file must have the footer.
ID3V2_HEADER_SIZE = 10
ID3V2_FOOTER_FLAG = 0x10
ID3V2_FOOTER_MAGIC = b'3DI'

# A Lyrics3 tag starts with 'LYRICSBEGIN'. Version 2 ends with a 6-digit
# size and 'LYRICS200'; version 1 ends with 'LYRICSEND' and is at most 5100
# bytes long, with no size field.
LYRICS3_BEGIN = b'LYRICSBEGIN'
LYRICS3_V2_END = b'LYRICS200'
LYRICS3_V1_END = b'LYRICSEND'
LYRICS3_V1_MAX_SIZE = 5100

# find_tag_blocks() stops looking for trailing tags after this many.
MAX_TRAILING_TAGS = 16

# An APEv2 tag (often written by ReplayGain tools) sits after the audio,
# usually before any ID3v1 tag, though some tools (mutagen among them) add it
# after one. It ends with a 32-byte footer starting 'APETAGEX'; the footer
# gives the tag's size, and a flag says a 32-byte header precedes it.
APE_FOOTER_SIZE = 32
APE_HAS_HEADER_FLAG = 1 << 31

# Bytes read at a time when hashing audio.
HASH_CHUNK_SIZE = 1 << 20

# UTF-8 text encoding, as numbered by the ID3v2.4 standard.
ID3_TEXT_ENCODING = 3

# Popular tag name -> the ID3v2.4 frame that holds it.
POPULAR_FRAME_MAP = {
    'ARTIST': 'TPE1',
    'ALBUMARTIST': 'TPE2',
    'ALBUM': 'TALB',
    'TITLE': 'TIT2',
    'DATE': 'TDRC',
    'GENRE': 'TCON',
    'TRACKNUMBER': 'TRCK',
    'DISCNUMBER': 'TPOS',
}

# detect_format() refuses a folder when the less common format makes up more
# than this share of the audio files it sampled.
MIXED_FORMAT_SHARE = 0.05

################################################################################
### Define types
################################################################################

@dataclass(frozen=True)
class AudioFormat:
    """
    One audio file format the tool can open.

    Attributes:
        name: 'flac' or 'mp3'.
        extension: Lowercase file extension, with the leading dot.
    """
    name: str
    extension: str


FLAC_FORMAT = AudioFormat('flac', '.flac')
MP3_FORMAT = AudioFormat('mp3', '.mp3')
FORMATS = {fmt.name: fmt for fmt in (FLAC_FORMAT, MP3_FORMAT)}

################################################################################
### MP3 tag access
################################################################################

class MP3TagsAdapter:
    """
    A dict-like view of a raw mutagen.id3.ID3 tag, keyed by the popular tag
    names (ARTIST, ALBUM, ...) instead of ID3 frame ids.

    It answers to the same calls a FLAC's Vorbis comments do: keys(), get(),
    [], []=, del, and 'in', with names matched without regard to case and
    each value returned as a list of strings. Only the tags in
    POPULAR_FRAME_MAP exist here, so keys() lists just those that are present
    with a non-empty value. Any other frame in the file (cover art,
    comments, ...) is left alone and never listed.
    """

    def __init__(self, id3_tag: mutagen.id3.ID3) -> None:
        """
        Args:
            id3_tag: The open tag to wrap. Edits made through this view
                change that same object.
        """
        self._id3 = id3_tag

    @staticmethod
    def _frame_id(key: str) -> Optional[str]:
        """Frame id for a tag name in any case, or None if the name is not a popular tag."""
        return POPULAR_FRAME_MAP.get(str(key).upper())

    def _values(self, frame_id: str) -> list[str]:
        """Non-empty values held by a frame, as plain strings, in stored order."""
        values = []
        for frame in self._id3.getall(frame_id):
            # str() because TDRC holds ID3TimeStamp objects, not plain strings.
            values.extend(str(value) for value in frame.text if str(value))
        return values

    def keys(self) -> list[str]:
        """
        Returns:
            Popular tag names present with at least one non-empty value.
        """
        return [name for name, frame_id in POPULAR_FRAME_MAP.items() if self._values(frame_id)]

    def get(self, key: str, default: Any = None) -> Any:
        """
        Args:
            key: Tag name, any case.
            default: Returned when the tag is missing or empty.

        Returns:
            The tag's values as a list of strings, or default.
        """
        frame_id = self._frame_id(key)
        if frame_id is None:
            return default
        return self._values(frame_id) or default

    def __contains__(self, key: str) -> bool:
        """True if the tag is present with a non-empty value."""
        return self.get(key) is not None

    def __getitem__(self, key: str) -> list[str]:
        """
        Args:
            key: Tag name, any case.

        Returns:
            The tag's values.

        Raises:
            KeyError: If the tag is not present.
        """
        values = self.get(key)
        if values is None:
            raise KeyError(key)
        return values

    def __setitem__(self, key: str, value: Union[str, list[str]]) -> None:
        """
        Replace a tag with the given value(s). An empty value or empty list
        removes the tag.

        Args:
            key: Tag name, any case.
            value: One value, or a list of values.

        Raises:
            KeyError: If key is not one of the popular tags.
        """
        frame_id = self._frame_id(key)
        if frame_id is None:
            raise KeyError(f"{key!r} is not a tag that can be written to an MP3")
        values = [value] if isinstance(value, str) else list(value)
        values = nfc_values(str(item) for item in values if str(item))
        self._id3.delall(frame_id)
        if values:
            frame_class = getattr(mutagen.id3, frame_id)
            self._id3.add(frame_class(encoding=ID3_TEXT_ENCODING, text=values))

    def __delitem__(self, key: str) -> None:
        """
        Args:
            key: Tag name, any case.

        Raises:
            KeyError: If the tag is not present.
        """
        frame_id = self._frame_id(key)
        if frame_id is None or not self._values(frame_id):
            raise KeyError(key)
        self._id3.delall(frame_id)


class MP3Audio:
    """
    An open MP3 file, shaped like mutagen's FLAC object for the calls the
    rest of the tool makes: .tags, audio[key], audio[key] = value,
    del audio[key], .add_tags(), .delete(), and .save().

    .tags is None when the file has no ID3v2 tag yet, as with a FLAC that has
    no Vorbis comments.
    """

    def __init__(self, path: str) -> None:
        """
        Args:
            path: Path to the MP3 file. An ID3v1 tag is read too: a file
                with only an ID3v1 tag is read from it, and a file with both
                gets the ID3v1 value for any field its ID3v2 tag lacks
                (mutagen's own behavior).

        Raises:
            mutagen.MutagenError: If the file cannot be opened or its tag
                cannot be read.
        """
        self.path = path
        self._id3: Optional[mutagen.id3.ID3]
        try:
            self._id3 = mutagen.id3.ID3(path)
        except mutagen.id3.ID3NoHeaderError:
            self._id3 = None

    @property
    def tags(self) -> Optional[MP3TagsAdapter]:
        """MP3TagsAdapter over the file's tag, or None if it has none."""
        if self._id3 is None:
            return None
        return MP3TagsAdapter(self._id3)

    @property
    def id3_version(self) -> Optional[tuple[int, ...]]:
        """
        Version the file's tag was read as, or None if it has no tag. An
        ID3v2 tag gives three numbers, such as (2, 4, 0). A file with only an
        ID3v1 tag gives two, such as (1, 1): mutagen reads the v1 footer when
        there is no v2 header.
        """
        if self._id3 is None:
            return None
        return tuple(self._id3.version)

    @property
    def frame_ids(self) -> list[str]:
        """Every frame key in the file's tag, including ones the tag view hides."""
        if self._id3 is None:
            return []
        return list(self._id3.keys())

    def add_tags(self) -> None:
        """Start an empty tag if the file has none. Does not save."""
        if self._id3 is None:
            self._id3 = mutagen.id3.ID3()

    def __getitem__(self, key: str) -> list[str]:
        """
        Args:
            key: Tag name, any case.

        Returns:
            The tag's values.

        Raises:
            KeyError: If the file has no tag, or the tag is not present.
        """
        tags = self.tags
        if tags is None:
            raise KeyError(key)
        return tags[key]

    def __setitem__(self, key: str, value: Union[str, list[str]]) -> None:
        """
        Set a tag, starting an empty ID3 tag first if the file has none.

        Args:
            key: Tag name, any case.
            value: One value, or a list of values.

        Raises:
            KeyError: If key is not one of the popular tags.
        """
        self.add_tags()
        tags = self.tags
        assert tags is not None
        tags[key] = value

    def __delitem__(self, key: str) -> None:
        """
        Args:
            key: Tag name, any case.

        Raises:
            KeyError: If the file has no tag, or the tag is not present.
        """
        tags = self.tags
        if tags is None:
            raise KeyError(key)
        del tags[key]

    def delete(self) -> None:
        """Clear every frame from the tag in memory, cover art included. Call save() to keep the change."""
        if self._id3 is not None:
            self._id3.clear()

    def save(self) -> None:
        """Write the tag to the file as ID3v2.4, and remove any ID3v1 tag."""
        self.add_tags()
        assert self._id3 is not None
        self._id3.save(self.path, v1=0, v2_version=ID3_V2_VERSION)


# Either kind of open audio file, for functions that work on both.
AudioFile = Union[FLAC, MP3Audio]

################################################################################
### Format selection and opening
################################################################################

def format_for_path(path: str) -> Optional[AudioFormat]:
    """
    Which supported format a file is, judged by its extension alone.

    Args:
        path: Path to a file.

    Returns:
        FLAC_FORMAT for .flac, MP3_FORMAT for .mp3 (either case), else None.
    """
    extension = os.path.splitext(path)[1].lower()
    for fmt in FORMATS.values():
        if fmt.extension == extension:
            return fmt
    return None


def detect_format(dir_path: str, sample_limit: int = 500) -> AudioFormat:
    """
    Work out which format a folder holds by counting its audio files.

    Walks dir_path until sample_limit FLAC/MP3 files have been seen and
    returns the more common format. A folder is not guessed at when the less
    common format makes up more than MIXED_FORMAT_SHARE of the sample.

    Args:
        dir_path: Folder to look in.
        sample_limit: How many audio files to count before stopping.

    Returns:
        The format the folder holds.

    Raises:
        ValueError: If no audio files are found, or the folder holds a real
            mix of both formats.
    """
    counts = {fmt.name: 0 for fmt in FORMATS.values()}
    seen = 0
    for _, dirnames, filenames in os.walk(dir_path):
        prune_excluded_dirs(dirnames)
        for name in filenames:
            fmt = format_for_path(name)
            if fmt is not None:
                counts[fmt.name] += 1
                seen += 1
        if seen >= sample_limit:
            break

    if seen == 0:
        raise ValueError(f"No FLAC or MP3 files found under {dir_path}")
    common = max(counts, key=lambda name: counts[name])
    other_share = (seen - counts[common]) / seen
    if other_share > MIXED_FORMAT_SHARE:
        raise ValueError(
            f"{dir_path} holds a mix of formats ({counts}); "
            f"name the format explicitly instead of detecting it"
        )
    return FORMATS[common]


class NFCFLAC(FLAC):
    """
    A mutagen FLAC that writes every tag value as NFC, so a value copied from
    a macOS file name (often NFD) is stored like every other tag in the library.
    """

    def __setitem__(self, key: str, value: Union[str, list[str]]) -> None:
        """
        Set a tag, with each string value normalized to NFC.

        Args:
            key: Tag name.
            value: One value, or a list of values.
        """
        super().__setitem__(key, nfc_values([value] if isinstance(value, str) else value))


def open_audio(path: str, fmt: Optional[AudioFormat] = None) -> AudioFile:
    """
    Open a FLAC or MP3 file for tag reading and writing.

    Args:
        path: Path to the audio file.
        fmt: The file's format. None means judge it by the file extension.

    Returns:
        The open file: a mutagen FLAC (NFCFLAC), or an MP3Audio.

    Raises:
        ValueError: If the format cannot be determined or is not supported.
        mutagen.MutagenError: If the file cannot be read.
    """
    if fmt is None:
        fmt = format_for_path(path)
    if fmt == FLAC_FORMAT:
        return NFCFLAC(path)
    if fmt == MP3_FORMAT:
        return MP3Audio(path)
    raise ValueError(f"Cannot open {path}: not a .flac or .mp3 file")


def id3_tag_problem(audio: AudioFile) -> Optional[str]:
    """
    Why an open MP3's tag breaks the rule that every MP3 has one ID3v2.4 tag
    and no ID3v1 tag, or None if it keeps the rule. Saving the file with
    MP3Audio.save() fixes either problem: it writes ID3v2.4 and removes an
    ID3v1 tag at the end of the file. Checking for ID3v1 reads the end of
    the file (has_id3v1), because mutagen does not say whether it found one.

    Args:
        audio: An open FLAC or MP3. A FLAC, and an MP3 with no tag at all,
            always keep the rule here.

    Returns:
        A short reason such as 'ID3v2.3 tag', 'ID3v1 tag only', or
        'ID3v2.3 tag, ID3v1 tag', or None.
    """
    if not isinstance(audio, MP3Audio):
        return None
    version = audio.id3_version
    if version is None:
        return None
    if version[0] != 2:
        return 'ID3v1 tag only'
    reasons = []
    if version[1] != ID3_V2_VERSION:
        reasons.append(f"ID3v2.{version[1]} tag")
    if has_id3v1(audio.path):
        reasons.append('ID3v1 tag')
    return ', '.join(reasons) or None


################################################################################
### Tag blocks: finding and removing every tag attached to a file
################################################################################

@dataclass(frozen=True)
class TagBlock:
    """
    One tag block in an audio file.

    Attributes:
        kind: TAG_ID3V2, TAG_ID3V1, TAG_APEV2, or TAG_LYRICS3.
        start: Byte offset where the block starts.
        end: Byte offset where it ends (exclusive).
    """
    kind: str
    start: int
    end: int


@dataclass(frozen=True)
class TagLayout:
    """
    Every tag block attached to an audio file, and where the audio sits
    between them.

    Attributes:
        leading: ID3v2 tags at the front, in file order. An MP3's own tag
            is the first; a FLAC should have none.
        trailing: Tags after the audio, in file order: ID3v1, APEv2,
            Lyrics3, and appended ID3v2 tags, in whatever order they were
            added.
        audio_start: Where the audio (for a FLAC, the 'fLaC' stream)
            starts.
        audio_end: Where it ends (exclusive).
    """
    leading: tuple[TagBlock, ...]
    trailing: tuple[TagBlock, ...]
    audio_start: int
    audio_end: int

    def kinds(self) -> list[str]:
        """
        Returns:
            The kind of every block, leading then trailing, in file order.
        """
        return [block.kind for block in self.leading + self.trailing]


def _syncsafe(data: bytes) -> int:
    """The integer in 4 'syncsafe' bytes: 7 bits in each."""
    value = 0
    for byte in data:
        value = (value << 7) | (byte & 0x7F)
    return value


def _trailing_block_at(handle: BinaryIO, floor: int, end: int, path: str) -> Optional[TagBlock]:
    """
    The tag block that ends at byte end, if there is one.

    Args:
        handle: The file, open for binary reading.
        floor: The block may not start before this offset (the end of the
            leading tags).
        end: Where the block would end.
        path: The file's path, for error messages.

    Returns:
        The block, or None if the bytes before end are not a known tag.

    Raises:
        ValueError: If a block's own size puts its start before floor.
    """
    def _read(offset: int, size: int) -> bytes:
        handle.seek(offset)
        return handle.read(size)

    def _block(kind: str, start: int) -> TagBlock:
        if start < floor:
            raise ValueError(f"{path}: its tags claim more bytes than the file holds")
        return TagBlock(kind, start, end)

    room = end - floor
    if room >= ID3V1_SIZE and _read(end - ID3V1_SIZE, 3) == b'TAG':
        # 'TAG' is also the tail of 'APETAGEX'; that is an APEv2 footer, not ID3v1.
        if end - ID3V1_SIZE - 3 < floor or _read(end - ID3V1_SIZE - 3, 3) != b'APE':
            return _block(TAG_ID3V1, end - ID3V1_SIZE)
    if room >= APE_FOOTER_SIZE:
        footer = _read(end - APE_FOOTER_SIZE, APE_FOOTER_SIZE)
        if footer[:8] == b'APETAGEX':
            tag_size, flags = struct.unpack('<I4xI', footer[12:24])
            if flags & APE_HAS_HEADER_FLAG:
                tag_size += APE_FOOTER_SIZE
            return _block(TAG_APEV2, end - tag_size)
    if room >= 2 * ID3V2_HEADER_SIZE:
        footer = _read(end - ID3V2_HEADER_SIZE, ID3V2_HEADER_SIZE)
        if footer[:3] == ID3V2_FOOTER_MAGIC:
            start = end - 2 * ID3V2_HEADER_SIZE - _syncsafe(footer[6:10])
            if start >= floor and _read(start, 3) == b'ID3':
                return _block(TAG_ID3V2, start)
    tail_size = len(LYRICS3_V2_END) + 6
    if room >= tail_size + len(LYRICS3_BEGIN):
        tail = _read(end - tail_size, tail_size)
        if tail.endswith(LYRICS3_V2_END) and tail[:6].isdigit():
            start = end - tail_size - int(tail[:6])
            if start >= floor and _read(start, len(LYRICS3_BEGIN)) == LYRICS3_BEGIN:
                return _block(TAG_LYRICS3, start)
        if tail.endswith(LYRICS3_V1_END):
            search_from = max(floor, end - LYRICS3_V1_MAX_SIZE)
            found = _read(search_from, end - search_from).rfind(LYRICS3_BEGIN)
            if found >= 0:
                return _block(TAG_LYRICS3, search_from + found)
    return None


def find_tag_blocks(path: str) -> TagLayout:
    """
    Find every tag block attached to an MP3 or FLAC file, whatever order
    they were added in. There is no index of them in the file, so each is
    found by its own marker. From the front: ID3v2 tags, one after another.
    From the back, repeatedly: whichever of an ID3v1 tag ('TAG', 128
    bytes), an APEv2 tag ('APETAGEX' footer with its size), an appended
    ID3v2 tag ('3DI' footer), or a Lyrics3 tag ('LYRICS200' or 'LYRICSEND')
    ends where the last one found starts, until none does. Only headers and
    footers are read.

    Args:
        path: Path to the audio file.

    Returns:
        The tag blocks, and where the audio sits between them.

    Raises:
        OSError: If the file cannot be read.
        ValueError: If a tag's size runs past the file.
    """
    with open(path, 'rb') as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()

        leading = []
        position = 0
        while True:
            handle.seek(position)
            header = handle.read(ID3V2_HEADER_SIZE)
            if len(header) < ID3V2_HEADER_SIZE or header[:3] != b'ID3':
                break
            block_end = position + ID3V2_HEADER_SIZE + _syncsafe(header[6:10])
            if header[5] & ID3V2_FOOTER_FLAG:
                block_end += ID3V2_HEADER_SIZE
            if block_end > size:
                raise ValueError(f"{path}: its tags claim more bytes than the file holds")
            leading.append(TagBlock(TAG_ID3V2, position, block_end))
            position = block_end

        trailing: list[TagBlock] = []
        end = size
        for _ in range(MAX_TRAILING_TAGS):
            block = _trailing_block_at(handle, position, end, path)
            if block is None:
                break
            trailing.insert(0, block)
            end = block.start

    return TagLayout(tuple(leading), tuple(trailing), position, end)


def has_id3v1(path: str) -> bool:
    """
    Whether an MP3 file has an ID3v1 tag among its trailing tags, in any
    position (see find_tag_blocks).

    Args:
        path: Path to the MP3 file.

    Returns:
        True if an ID3v1 tag was found. False if not, or the file cannot be
        read.
    """
    try:
        return TAG_ID3V1 in find_tag_blocks(path).kinds()
    except (OSError, ValueError):
        return False


def truncate_at(path: str, size: int) -> Optional[str]:
    """
    Cut a file off after its first size bytes: used to remove every tag
    after the audio at once (TagLayout.audio_end).

    Args:
        path: Path to the file.
        size: Bytes to keep.

    Returns:
        An error message, or None on success.
    """
    try:
        with open(path, 'r+b') as handle:
            handle.truncate(size)
    except OSError as e:
        return f"{path}: could not remove the tags at the end of the file ({e})"
    return None


def remove_byte_range(path: str, start: int, end: int) -> Optional[str]:
    """
    Remove bytes start to end from a file, moving everything after them
    down: used to remove an extra ID3v2 tag at the front of an MP3.

    Args:
        path: Path to the file.
        start: First byte to remove.
        end: First byte to keep after them.

    Returns:
        An error message, or None on success.
    """
    try:
        with open(path, 'r+b') as handle:
            read_at, write_at = end, start
            while True:
                handle.seek(read_at)
                chunk = handle.read(HASH_CHUNK_SIZE)
                if not chunk:
                    break
                handle.seek(write_at)
                handle.write(chunk)
                read_at += len(chunk)
                write_at += len(chunk)
            handle.truncate(write_at)
    except OSError as e:
        return f"{path}: could not remove bytes {start} to {end} ({e})"
    return None


def strip_id3v1(path: str) -> Optional[str]:
    """
    Remove the ID3v1 tag from an MP3 file, leaving its ID3v2 tag as it is.

    Args:
        path: Path to the MP3 file.

    Returns:
        An error message, or None on success (including when the file had
        no ID3v1 tag).
    """
    try:
        mutagen.id3.delete(path, delete_v1=True, delete_v2=False)
    except (MutagenError, OSError) as e:
        return f"{path}: could not remove ID3v1 tag ({e})"
    return None

def apev2_keys(path: str) -> Optional[list[str]]:
    """
    The item names in a file's APEv2 tag, if mutagen can find one. An APEv2
    tag (often written by ReplayGain tools) sits after the audio. Used only
    to name the items in a report; find_tag_blocks decides whether a tag is
    there.

    Args:
        path: Path to the MP3 file.

    Returns:
        The item names, sorted (an empty list for a tag with no items), or
        None if the file has no APEv2 tag.

    Raises:
        mutagen.MutagenError: If the file cannot be read.
    """
    try:
        return sorted(mutagen.apev2.APEv2(path).keys())
    except mutagen.apev2.APENoHeaderError:
        return None


################################################################################
### MP3 audio identity
################################################################################

def mp3_frame_range(path: str) -> tuple[int, int]:
    """
    Where an MP3's audio bytes start and end, leaving out every tag block
    (see find_tag_blocks). Only the tag headers and footers are read.

    Args:
        path: Path to the MP3 file.

    Returns:
        (start, end): byte offsets, end exclusive.

    Raises:
        OSError: If the file cannot be read.
        ValueError: If the tags claim more bytes than the file holds.
    """
    layout = find_tag_blocks(path)
    return layout.audio_start, layout.audio_end


def mp3_audio_md5(path: str) -> str:
    """
    The MD5 of an MP3's compressed audio bytes, with its tags left out
    (see mp3_frame_range). Tag edits, renames, and moves leave it unchanged;
    only new audio changes it. The audio is not decoded. It has the same
    32-character shape as a FLAC's STREAMINFO checksum, so both fit the
    catalog's audio_md5 column.

    Args:
        path: Path to the MP3 file.

    Returns:
        32-character hex string.

    Raises:
        OSError: If the file cannot be read.
        ValueError: If the tags claim more bytes than the file holds.
    """
    start, end = mp3_frame_range(path)
    digest = hashlib.md5()
    with open(path, 'rb') as handle:
        handle.seek(start)
        remaining = end - start
        while remaining > 0:
            chunk = handle.read(min(HASH_CHUNK_SIZE, remaining))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest()
