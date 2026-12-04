################################################################################
### conftest.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared test doubles for mutagen FLAC objects and sox subprocess calls,
### used by tests exercising the missing-checksum repair machinery across
### src/utils.py, src/catalog.py, and src/write.py; and small MP3 files built
### in a temporary folder, shared by the cleanup and catalog tests.
################################################################################

import io
import os
import struct

import mutagen.id3
from mutagen.flac import FLAC

################################################################################
### Fake mutagen FLAC objects
################################################################################

class FakeInfo:
    def __init__(self, md5_signature):
        self.md5_signature = md5_signature

class FakeAudio:
    """Minimal stand-in for mutagen FLAC for catalog scanning."""

    def __init__(self, tags, md5_signature=1):
        self.tags = tags
        self.info = FakeInfo(md5_signature)
        self.saved = False

    def save(self):
        self.saved = True

SAMPLE_TAGS = {
    'Composer': ['Ludwig van Beethoven'],
    'Album': ['Symphony No 5'],
    'Year Recorded': ['1963'],
    'Orchestra': ['Berlin Philharmonic'],
    'Conductor': ['Herbert von Karajan'],
    'Soloists': [''],
    'Arranger': [''],
    'Genre': ['Classical'],
    'DiscNumber': ['1'],
    'TrackNumber': ['1'],
    'Title': ['Symphony No 5, Op 67, in C minor - I. Allegro con brio'],
    'TrackTitle': [''],
    'Work': ['Symphony'],
    'Work Number': ['No 5'],
    'InitialKey': ['C minor'],
    'Catalog #': [''],
    'Opus': ['Op 67'],
    'Opus Number': [''],
    'Epithet': [''],
    'Movement': ['I. Allegro con brio'],
}

# Popular-library tags, keyed on the Vorbis keys the popular schema reads
# (config/library-schema.yml). ALBUMARTIST is present because the track artist
# ("Cropper, Steve") is not the album's billed artist.
POPULAR_SAMPLE_TAGS = {
    'ARTIST': ['Cropper, Steve'],
    'ALBUMARTIST': ['Cropper, Steve and Felix Cavaliere'],
    'ALBUM': ['Nudge It Up a Notch'],
    'TITLE': ['One of Those Days'],
    'DATE': ['2008'],
    'GENRE': ['Soul'],
    'TRACKNUMBER': ['1'],
    'DISCNUMBER': ['1'],
}

################################################################################
### Fake sox subprocess calls
################################################################################

class FakeCompletedProcess:
    """Minimal stand-in for subprocess.CompletedProcess."""

    def __init__(self, returncode=0, stdout=b'', stderr=b''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

def fake_sox_run(command, capture_output=True):
    """
    Fake subprocess.run for a successful sox re-encode: writes the source
    path (command[1]) as bytes into the destination temp file (command[-1]),
    so a paired FLAC fake can tell which original file a given temp file
    came from. Mirrors real sox, which must write to a real (seekable)
    file, not a pipe, to compute a correct checksum -- see
    repair_missing_checksum's docstring.
    """
    source_path = command[1]
    dest_path = command[-1]
    with open(dest_path, 'wb') as f:
        f.write(f"REENCODED:{source_path}".encode())
    return FakeCompletedProcess(returncode=0)

def mock_sox_success(mocker):
    """Mock subprocess.run to simulate sox successfully re-encoding any input."""
    return mocker.patch('src.utils.subprocess.run', side_effect=fake_sox_run)

def mock_sox_failure(mocker, stderr=b'sox FAIL formats: could not decode file'):
    """Mock subprocess.run to simulate sox failing on any input (no output file written)."""
    return mocker.patch(
        'src.utils.subprocess.run',
        return_value=FakeCompletedProcess(returncode=1, stdout=b'', stderr=stderr),
    )

def make_flac_side_effect(audios, reencoded_md5_by_path=None):
    """
    Build a FLAC(...) side_effect for tests: dispatches on path for
    original-file reads (via `audios`), and on the source path marker
    written into a temp file by fake_sox_run (via `reencoded_md5_by_path`)
    for re-encoded-file reads.
    """
    def fake_flac(path):
        if path in audios:
            return audios[path]
        with open(path, 'rb') as f:
            marker = f.read().decode()
        original_path = marker.split("REENCODED:", 1)[1]
        return FakeAudio(dict(SAMPLE_TAGS), md5_signature=reencoded_md5_by_path[original_path])
    return fake_flac

################################################################################
### Small MP3 files
################################################################################

# A fake MPEG frame header, then filler. Stands in for the audio bytes;
# mutagen only reads the tags around it.
FAKE_MP3_AUDIO = b'\xff\xfb\x90\x64' + b'\x00' * 400

POPULAR_FRAMES = {
    'TPE1': 'Oysterhead',
    'TPE2': 'Oysterhead',
    'TALB': 'The Grand Pecking Order',
    'TIT2': 'Little Faces',
    'TDRC': '2001',
    'TCON': 'Rock',
    'TRCK': '01',
    'TPOS': '1',
}

def id3v1_footer(title='Old Title', artist='Old Artist', album='Old Album', year='1999'):
    """A 128-byte ID3v1.1 tag."""
    footer = (b'TAG' + title.encode().ljust(30, b'\x00') + artist.encode().ljust(30, b'\x00')
              + album.encode().ljust(30, b'\x00') + year.encode() + b'\x00' * 29 + b'\x05' + b'\x11')
    assert len(footer) == 128
    return footer

def make_mp3(path, frames=None, extra_frames=(), v1=False, v2_version=4, audio=FAKE_MP3_AUDIO):
    """
    Write a fake MP3 at path. frames is a {frame id: text} dict of text
    frames for the ID3v2 tag (None: no ID3v2 tag); extra_frames are frame
    objects added as they are. v1 appends an ID3v1 tag whose values differ
    from the ID3v2 ones. audio stands in for the audio bytes.
    """
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(audio)
    if frames is not None:
        tag = mutagen.id3.ID3()
        for frame_id, text in frames.items():
            tag.add(getattr(mutagen.id3, frame_id)(encoding=3 if v2_version == 4 else 1, text=[text]))
        for frame in extra_frames:
            tag.add(frame)
        if v2_version == 3:
            tag.update_to_v23()
        tag.save(path, v1=0, v2_version=v2_version)
    if v1:
        with open(path, 'ab') as f:
            f.write(id3v1_footer())
    return str(path)

def id3v2_tag_bytes(frames, appended=False):
    """
    The bytes of an ID3v2.4 tag holding the given {frame id: text} frames,
    as it would sit at the front of a file. appended=True adds the '3DI'
    footer an ID3v2 tag at the end of a file must have.
    """
    tag = mutagen.id3.ID3()
    for frame_id, text in frames.items():
        tag.add(getattr(mutagen.id3, frame_id)(encoding=3, text=[text]))
    buffer = io.BytesIO()
    tag.save(buffer, v1=0, padding=lambda info: 0)
    data = bytearray(buffer.getvalue())
    if appended:
        data[5] |= 0x10
        data += b'3DI' + bytes(data[3:10])
    return bytes(data)

def lyrics3v2_block(text=b'IND0000200'):
    """The bytes of a Lyrics3 version 2 tag."""
    body = b'LYRICSBEGIN' + text
    return body + str(len(body)).zfill(6).encode() + b'LYRICS200'

# Stands in for a FLAC's audio frames; mutagen only reads the metadata blocks.
FAKE_FLAC_FRAMES = b'\xff\xf8' + b'\x07' * 300

def make_flac(path, tags=None):
    """
    Write a small FLAC at path: the 'fLaC' marker, a STREAMINFO block
    (44.1 kHz, 2 channels, 16 bits, audio checksum 1), then fake frames. tags
    is a {Vorbis name: value} dict saved with mutagen (which also adds a
    padding block).
    """
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    streaminfo = struct.pack('>HH', 4096, 4096) + b'\x00' * 6
    streaminfo += ((44100 << 44) | (1 << 41) | (15 << 36)).to_bytes(8, 'big') + (1).to_bytes(16, 'big')
    with open(path, 'wb') as f:
        f.write(b'fLaC' + bytes([0x80, 0, 0, len(streaminfo)]) + streaminfo + FAKE_FLAC_FRAMES)
    audio = FLAC(str(path))
    for key, value in (tags or {'ALBUM': 'Ultraworld'}).items():
        audio[key] = value
    audio.save()
    return str(path)

