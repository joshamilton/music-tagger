# Custom Tagging of Music Files
Copyright (c) 2026, Joshua J. Hamilton  
Email: <joshamilton@gmail.com>  
URL: <https://www.linkedin.com/in/joshamilton/>  
URL: <https://github.com/joshamilton/>  
All rights reserved.

A vibe-coded command-line utility for managing metadata tags in classical and popular music FLAC files, plus related collection-maintenance commands. This tool helps maintain consistent tagging across my music collection by extracting information from file paths and existing tags.

The tool was written to reflect my personal idiosyncrasies, so it is probably not suitable for general use.

## Features

### Classical only:
The core of the repo, developed to help me standardize my classical music tags. These two features were mostly written by hand.
- `read`: Reads existing FLAC metadata tags and file path information. Attempts to extracts structured information from file names, including:
  - Composer
  - Album
  - Year Recorded
  - Orchestra
  - Conductor
  - Soloists
  - Genre
  - DiscNumber and TrackNumber
  - Work metadata (opus numbers, catalog numbers, keys, etc.)
- `write`: Batch updates tags from Excel files.

### Both modes:
These commands accept the `--library-type` flag but behave the same either way. 
- `structure`: Organizes album directories and their contents
- `convert-flac-to-flac`: Converts high-resolution FLAC files to 16-bit 44 kHz
- `convert-flac-to-mp3`: Converts FLAC files to MP3 files
- `remove_flac`: Removes FLAC, log, cue, files after converting an album to MP3

### Mode-dependent behavior:
Behavior of these commands depends on the `--library-type` flag.
- `cleanup`: Removes files and tags that are not allowed. For popular, `--library-format` picks the Lossless (FLAC) or Lossy (MP3) copy of the library
- `catalog`: Builds a database and XLSX catalog of every tagged track. For popular, `--library-format` picks the Lossless (FLAC) or Lossy (MP3) copy of the library, each with its own database
- `standardize`: Brings folder and tag structure into compliance with my personal standards, and flags items which require manual review and correction. For popular, `--library-format` picks the Lossless (FLAC) or Lossy (MP3) copy of the library

### Popular only:
- `mirror`: Determine what content the Lossy library holds, via flag `--lossy-holds`:
    - `all`: an exact mirror of the Lossless library, where each Lossy album that is not a mirror of its Lossless album is deleted and converted again from the FLAC files
    - `unique`: only the albums that Lossless does not have, where each Lossy album that has a Lossless album is deleted

## Prerequisites

### Clone the repository
```bash
git clone git@github.com:joshamilton/music-tagger.git
cd music-tagger
```

### Setup the environment
```bash
mamba env create -f config/music-tagger.yml
mamba activate music-tagger
```

## Running in Docker on a Synology NAS

Music files on an NAS are normally reached over a network share (SMB/AFP), which is slow for a large collection. Running the tool in a container on the NAS itself, against its local disk, removes that network bottleneck.

### One-time setup
Add an entry for the NAS to your local machine's `~/.ssh/config` (key-based auth):
```
Host synology-nas
    HostName <nas-ip-or-hostname>
    User <your-nas-username>
    IdentityFile <path-to-your-ssh-key>
```

Create a Docker context on your local machine that points at the NAS over that SSH connection, and make it the active context:
```bash
docker context create synology --docker "host=ssh://synology-nas"
docker context use synology
```

Edit `docker-compose.yml` and change the `/volume1/music` line to the real path of your music library on the NAS.

The container needs to belong to a group the Synology ACL grants access to. Check the ACL on your music library folder:
```bash
synoacltool -get /path/to/your/music/library
```
Look for a `group:<name>:allow:...rwx...` entry and note that group's gid. Copy `.env.example` to `.env` and set `MUSIC_GID` to it. This adds the container to that group, so it can read and write the mounted library.

### Deploy from your local machine
```bash
./deploy.sh
```
This builds the image on the NAS's Docker daemon from your local machine's current checkout, and (re)starts the container. Re-run it after any code change you want reflected on the NAS.

### Connect VS Code (Attach to Running Container)
Open the Command Palette and run "Dev Containers: Attach to Running Container...", then select `music-tagger`.

### Run the tool
From a terminal in the attached VS Code window, run the tool as usual but against `/music`:
```bash
python /workspace/src/tagger.py standardize --library-type popular --library-format lossless --mode live --dir /music/Lossless
```

### Stopping
```bash
docker --context synology compose down
docker context use default
```

## Tag Fields
Both schemas (`classical` and `popular`) live in `config/library-schema.yml`. The `--library-type` flag specifies which to use. `write` writes each non-empty Excel column as a FLAC Vorbis comment using these exact field names:

### Classical 
Work Metadata
- `Work`: The main musical work (e.g. "Symphony", "String Quartet")
- `Work Number`: Numerical designation (e.g. "No 41")
- `InitialKey`: Key signature (e.g. "C major", "E-flat")
- `Catalog #`: Standard catalog reference (e.g. "K 551", "BWV 1046")
- `Opus`: Opus designation (e.g. "Op 55")
- `Opus Number`: Sub-designation within opus (e.g. "No 1")
- `Epithet`: Common name (e.g. "Jupiter", "Eroica")
- `Movement`: Movement number and tempo (e.g. "I. Allegro con brio")
- `Title`: Always reconstructed by `write` from the work fields above (any `Title` column in the Excel is overwritten). Present parts are joined in this order:
  `Work`, `Work Number`, `Catalog #`, `Opus`, `Opus Number`, in `InitialKey`, '`Epithet`' - `Movement`
  Example: `Symphony, No 41, K 551, in C major, 'Jupiter' - I. Allegro`
- `TrackTitle`: Optional field for a manually-entered source title (added by JRiver)

Recording Metadata
- `Album`: Full album title
- `Year Recorded`: Recording year
- `Orchestra`: Performing ensemble
- `Conductor`: Conductor name
- `Soloists`: Soloist(s) name(s)
- `Arranger`: Arranger name (when present)
- `Composer`: Composer name
- `Genre`: Musical period/style
- `DiscNumber`: For multi-disc sets
- `TrackNumber`: Position on disc

### Popular
- `Genre`: Musical genre
- `Artist`: Performing artist
- `AlbumArtist`: For compilations (albums with multiple artists), a singular artist to be used for filing
- `Date`: The year of first release for contemporaneous studio albums and greatest-hits compilations, and the year each track was recorded for live albums, posthumous albums, and compilations of archival recordings.
- `Album`: Full album title
- `DiscNumber`: For multi-disc sets
- `TrackNumber`: Position on disc
- `Title`: Title of the song

## Multi-Valued tags

Some tags can hold more than one value:
- Classical: `Composer` and `Soloists`
- Popular: `Artist` and `AlbumArtist`
Each is stored as a single Vorbis comment as a `; `-separated list, sorted alphabetically.

Standardize mode collapses any tag it finds with more than one comment into a single `; `-joined one.
- `dry-run`/`live`'s bulk-retag companion CSVs list each tag value as its own row, not the whole joined string, so a correction only has to name the one entry that's wrong.
- `catalog`'s XLSX export splits a multi-valued tag into one row per value in any summary tab that includes it.

## Accented names: NFC and NFD

A letter with an accent, such as the `é` in `André`, can be stored as Unicode text in two ways. NFC stores it as one character. NFD stores it as two characters: the letter `e`, then a separate accent mark. The two look the same on screen, but they are stored differently, so a program that looks for a name in one form can fail to find the same name stored in the other.

`music-tagger` writes tag values as NFC, because tools that read them (players, media servers) expect NFC encodings. `music-tagger` also writes file and folder names derived from tags. These also use NFC.

However, macOS shows the names as NFD when accessing a network drive using SMB. Therefore, whenever `music-tagger` checks whether a file or folder exists, or opens or renames a file or folder, it looks the name up as the mount lists it (NFC or NFD), using `real_path` in `src/utils.py`

## Usage
All commands are invoked through `python src/tagger.py <command> ...`.

```bash
python src/tagger.py --help
python src/tagger.py <command> --help
python src/tagger.py <command> --library-type {classical, popular}
```
Every command requires `--library-type` (`classical` or `popular`), No default. Selects the tag/field schema to be used and drives behavior.

### Logging
Every command writes a timestamped log file to `logs/` and shows on-screen progress. Two flags are available on every command:
- `--log-level` — Verbosity shown on screen (default: `INFO`). One of `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`.
- `--log-file` — Path to the log file (default: `logs/<command>_<timestamp>.log` in the repository root).

### Reading Tags
Read existing tags from a directory of FLAC files:

```bash
python src/tagger.py \
    read \
    --library-type classical \
    --dir path/to/music/files \
    --excel_out tags.xlsx
```

This will:
- Scan the directory recursively for FLAC files
- Extract tags and path information
- Save the results to the specified Excel file

Arguments:
- `--dir`: Directory containing music files (required)
- `--excel_out`: Output Excel file (required)

### Writing Tags
Update tags from an Excel file:

```bash
python src/tagger.py \
    write \
    --library-type classical \
    --excel_in updated_tags.xlsx \
    --excel_out failed_tags.xlsx
```

This will:
- Read tags from the input Excel file
- Repair any file that's missing an audio checksum before writing its tags
- Update the FLAC files with new tags
- Rename each file to `NN - Title.flac`, with the track number zero-padded to the album's highest track number (so a 10-track album uses `01`, a 100-track disc uses `001`). The `TrackNumber` tag is padded to the same width
- Save any failed operations to the output Excel file

Arguments:
- `--excel_in`: Input Excel file with tags (required)
- `--excel_out`: Output Excel file for failed tags (required)

### Cleanup
Remove files an album folder may not hold, and tags that are not allowed. The allowed files for each copy of the library, and the allowed FLAC tags for each library type, are listed in `config/library-schema.yml`.

```bash
python src/tagger.py \
    cleanup \
    --library-type {classical, popular} \
    [--library-format {lossless, lossy}] \
    --dir path/to/music/files \
    [--dry-run]
```

Example, the Lossy library in Docker:

```bash
python /workspace/src/tagger.py cleanup --library-type popular --library-format lossy --dir /music/Lossy --dry-run
```

This will:

- Find and remove files that the copy of the library may not hold:
    - `lossless`: anything that is not FLAC, CUE, LOG, PDF, `README.txt`, or `Setlist Info.txt`
    - `lossy`: anything that is not MP3, PDF, `README.txt`, or `Setlist Info.txt` (so `.flac`, `.cue`, and `.log` files are removed)
- Never delete a file that sits directly in the library root, such as `catalog-popular.db` or the reports. The root is the folder holding the Super-Genre folders (popular, found from `--dir`), or `--dir` itself (classical)
- Rename a file with an uppercase extension (.FLAC, .MP3, .LOG) to lowercase
- Find every tag attached to each audio file, whatever order the tags were added in: ID3v2 tags at the front, and ID3v1, APEv2 (often written by ReplayGain tools), Lyrics3, and appended ID3v2 tags at the end
- FLAC: keep only the file's own Vorbis comments. Strip any comment not on the allowed list for this `--library-type`, remove every other tag attached to the file, remove every embedded picture (cover art and any other `PICTURE` block), and add a default padding block so later tag writes stay fast
- MP3: keep only the file's own ID3v2 tag, with only the popular tags in it. Remove every ID3v2 frame that is not one of the popular tags (cover art, comments, ReplayGain and other `TXXX` frames), and every other tag attached to the file. A file with a disallowed frame or an ID3v1 tag keeps its popular tag values and is saved as ID3v2.4. A field missing from the ID3v2 tag takes the ID3v1 value, so a file whose only tag was ID3v1 keeps those values; `standardize` then checks them
- Remove tags without touching the audio. A file with nothing to remove is not touched
- Write reports to `--output-dir`, listing what was changed (or, with `--dry-run`, what would be changed):
    - `cleanup_rename.txt`, `cleanup_delete.txt`, `cleanup_busy.txt`: files renamed, deleted, or skipped because they were in use
    - `cleanup_tags.csv`: every tag removed, one row each, with columns `path`, `tag_type`, and `tag`. `tag_type` is `Vorbis` (a FLAC's own tags), `Picture` (a FLAC's embedded picture), `ID3v2`, `ID3v1`, `APEv2`, or `Lyrics3`. `tag` is the Vorbis name, the picture type (such as `COVER_FRONT`), the ID3v2 frame (such as `APIC:cover`), the APEv2 item (such as `REPLAYGAIN_TRACK_GAIN`), or `(entire tag)` for a tag removed as a whole
    - `cleanup_padding.csv` (lossless only): each FLAC that lacked a padding block

#### Speed on a large library

- `--jobs N` (default 6) scans and fixes FLAC or MP3 files in parallel, and renames/deletes non-music files in parallel
- `--file-list-out path.txt` writes every file path found this run, one per line
- `--file-list path.txt` on a later run reads that file and skips the discovery walk of `--dir`. Since it's a snapshot of what the tree looked like when it was written, a file added to the library afterward won't be seen until a plain walk (no `--file-list`) is run again

Arguments:
- `--library-type`: `classical` or `popular` (required)
- `--library-format`: `lossless` (FLAC files) or `lossy` (MP3 files). Required with `popular`. With `classical` only `lossless` is accepted, and it is the default
- `--dir`: Directory to scan for files (required)
- `--dry-run`: Generate the reports without making changes
- `--output-dir`: Folder for the reports (default: the library root, as above)
- `--file-list`: Text file of paths from an earlier `--file-list-out`; skips the discovery walk
- `--file-list-out`: Write the discovered file paths, one per line, to this file
- `--jobs`: Parallel threads for scanning and fixing files (default 6). `--jobs 1` runs serially

### Remove FLAC
Deletes FLAC, log, cue, accurip, playlist (`.m3u`/`.m3u8`), and image (`.jpg`/`.png`/`.tif`/`.bmp`) files, leaving behind only the mp3s.

```bash
python src/tagger.py \
    remove-flac \
    --library-type {classical, popular} \
    --dir path/to/music/files
```

Arguments:
- `--library-type`: `classical` or `popular` (required; no effect on this command)
- `--dir`: Directory to scan for files (required)

### Convert FLAC to FLAC
Convert FLAC files that are not already 16-bit 44 kHz to 16-bit 44 kHz. Supports an overwrite option and dry-run reports. Works on FLAC files only (the Lossless library).

```bash
python src/tagger.py \
    convert-flac-to-flac \
    --library-type {classical, popular} \
    --dir path/to/music/files \
    [--output-dir path/to/reports] \
    [--dry-run] [--overwrite]
```

Or convert from a previously generated file list:

```bash
python src/tagger.py \
    convert-flac-to-flac \
    --library-type {classical, popular} \
    --file-list path/to/library/convert_flac_to_flac.csv \
    [--output-dir path/to/reports] \
    [--overwrite]
```

Reports, written to `--output-dir`. Each is written on every run that produces it, even when it has no rows, so it replaces the report of an earlier run in the same folder:
- `convert_flac_to_flac.csv` -- dry run: each FLAC to convert, with its bit depth and sample rate. Feed it back with `--file-list`
- `convert_flac_to_flac_failures.csv` -- every `--dir` scan: FLAC files whose bit depth and sample rate could not be read (corrupt or unreadable)
- `convert_flac_to_flac_errors.csv` -- every run that converts: files sox failed to convert, with the error
- `convert_flac_to_flac_warnings.csv` -- every run that converts: files sox converted but warned about (for example, "dither clipped N samples")

A `--file-list` run does no scan, so it leaves `convert_flac_to_flac_failures.csv` from the dry run in place; a dry run converts nothing, so it leaves `convert_flac_to_flac_errors.csv` and `convert_flac_to_flac_warnings.csv` in place.

Arguments:
- `--library-type`: `classical` or `popular` (required). Used only to find the library root for the reports
- `--dir`: Directory to scan for FLAC files (must specify `--dir` or `--file-list`)
- `--file-list`: CSV of files to convert (must specify `--dir` or `--file-list`)
- `--output-dir`: Folder for the reports (default: the library root -- for popular, the folder holding the Super-Genre folders, found from `--dir`; for classical, `--dir` itself; with only `--file-list`, the folder the file list is in)
- `--dry-run`: Generate a report of files to convert without converting
- `--overwrite`: Overwrite the original files after conversion

### Convert FLAC to MP3
Convert every FLAC file to an MP3 file next to it, with the same name and `.mp3`. ffmpeg with libmp3lame, LAME VBR quality 0 (V0), ID3v2.4, no ID3v1 tag, no cover art, and the tags carried over from the FLAC file.

```bash
python src/tagger.py \
    convert-flac-to-mp3 \
    --library-type {classical, popular} \
    --dir path/to/music/files \
    [--output-dir path/to/reports] \
    [--jobs N] \
    [--dry-run] [--overwrite]
```

Or convert from a previously generated file list:

```bash
python src/tagger.py \
    convert-flac-to-mp3 \
    --library-type {classical, popular} \
    --file-list path/to/library/convert_flac_to_mp3.csv \
    [--output-dir path/to/reports] \
    [--jobs N] \
    [--dry-run] [--overwrite]
```

Reports, written to `--output-dir`. Each is written on every run that produces it, even when it has no rows, so it replaces the report of an earlier run in the same folder:
- `convert_flac_to_mp3.csv` -- dry run: `file_path`, `mp3_path`, and `action` (`convert` or `exists`)
- `convert_flac_to_mp3_errors.csv` -- every run that converts: `file_path` and `error`

Arguments:
- `--library-type`: `classical` or `popular` (required). Used only to find the library root for the reports
- `--dir`: Directory to scan for FLAC files (must specify `--dir` or `--file-list`)
- `--file-list`: CSV with a `file_path` column; used instead of the scan of `--dir`. Every path must end in `.flac`
- `--output-dir`: Folder for the reports (default: the same as for `convert-flac-to-flac`)
- `--jobs`: Tracks converted at the same time (default: 3)
- `--dry-run`: Generate a report of files to convert without converting
- `--overwrite`: Delete each FLAC once its MP3 is in place. A FLAC whose conversion failed is kept. Ignored with `--dry-run`

### Structure
Organize and clean up album directories.

```bash
python src/tagger.py \
    structure \
    --library-type {classical, popular} \
    --dir path/to/music/files \
    --mode {make_scans, fix_scans, rename_dirs, cleanup, all} \
    --output-csv output.csv \
    [--dry-run]

```

For the chosen `--mode`, this will:

- **`make_scans`**:
    - Merge every image and PDF in each album subfolder into one `Scans.pdf`
    - Reduce image sizes to a max of 72 dpi, so a dpi=1 scan doesn't produce an enormous page
    - Delete the original image and PDF files once `Scans.pdf` is written

- **`fix_scans`**:
    - Within existing `Scans.pdf` files, reduce image sizes to a max of 72 dpi, so a dpi=1 scan doesn't produce an enormous page

- **`rename_dirs`**:
   - Renames disc-like folders (CD, disc, disk, etc) to a standardized format (`Disc #`)

- **`cleanup`**:
   - Remove files that do not match allowed extensions (`.pdf`, `.log`, `.cue`, `.flac`, `.ape`, `.wv`, `.wav`)
   - Remove empty directories
   - Note: this is distinct from the top-level `cleanup` command

- **`all`**:
   - Combines `make_scans`, `fix_scans`, `rename_dirs`, and `cleanup` into a single operation, in that order

Every mode records its actions (or, with `--dry-run`, what it would do) to the output CSV, one section per mode.

The CSV file summarizes all actions performed, or that would be performed in `--dry-run` mode. Each mode is separated by a blank line and includes appropriate headers.

Arguments:
- `--library-type`: `classical` or `popular` (required; no effect on this command)
- `--dir`: Directory to process (required)
- `--mode`: Mode of operation (required). Options:
  - `make_scans`
  - `fix_scans`
  - `rename_dirs`
  - `cleanup`
  - `all`
- `--dry-run`: Logs actions without making changes
- `--output-csv`: Path to the output CSV file summarizing all actions (default: `output.csv` in `--dir`)

### Standardize
Brings folder and tag structure into compliance with my personal standards, and flags items which require manual review and correction. For popular, it works on either copy of the library: `--library-format lossless` (FLAC files) or `--library-format lossy` (MP3 files). Classical is lossless only.

Has three modes, selected with `--mode`:
- `dry-run`: writes one row per album that needs fixing, and changes nothing.
- `live`: applies automatic fixes, then writes a report of what is left for manual review (a subset of what `dry-run` writes).
- `apply`: applies the rows from a `--file-list` you reviewed and marked `planned`.

```bash
# dry-run
python src/tagger.py standardize \
    --library-type {classical, popular} \
    [--library-format {lossless, lossy}] \
    --mode dry-run \
    --dir path/to/library \
    [--output-dir path/to/reports]

# live
python src/tagger.py standardize \
    --library-type {classical, popular} \
    [--library-format {lossless, lossy}] \
    --mode live \
    --dir path/to/library \
    [--output-dir path/to/reports]

# apply
python src/tagger.py standardize \
    --library-type {classical, popular} \
    [--library-format {lossless, lossy}] \
    --mode apply \
    --dir path/to/library \
    --file-list path/to/library/standardize.csv
```

Example, a dry run of one Super-Genre of the Lossy library in Docker, with the reports in their own folder:

```bash
python /workspace/src/tagger.py standardize \
    --library-type popular \
    --library-format lossy \
    --mode dry-run \
    --dir "/music/Lossy/Electronic" \
    --output-dir "/music/standardize-reports/Electronic"
```

The reports go to `--output-dir`, which defaults to the library root (for popular, the folder holding the Super-Genre folders, found from `--dir`; for classical, `--dir` itself). The main report is `standardize.csv`; the bulk-retag files are named after it (`standardize_genres.csv`, and so on). A run overwrites the reports of an earlier run in the same folder.

`live` mode will automatically update the library to comply with the following standards, and flag items which require manual review and correction:

#### Standards

##### Both Libraries

- An album folder must contain no subfolders OR two more more `Disc` subfolders
- Every subfolder of an album folder is a disc folder named exactly `Disc NN`
    - `NN` must be zero-padded to the digit width of the highest disc number
    - Disc numbers must run `1..D` with no gaps, counting only the disc folders that hold audio. A gap is closed by renumbering the discs, in their current order
    - Trailing subtitles are not allowed
- A `Disc` folder must contain audio files (`.flac` in lossless, `.mp3` in lossy). One with no audio is not a disc: it is deleted, together with any `.cue` and `.log` file in it (the file names are logged as a warning). If it holds a `.pdf`, the album is blocked instead
- A single lone `Disc` folder is not allowed
- Non-disc subfolders are not allowed. One holding no file to keep (lossless: `.flac`, `.cue`, `.log`, `.pdf`; lossy: `.mp3`, `.pdf`) is deleted; one holding such a file blocks the album
- `DISCNUMBER` is present only on multi-disc albums
    - Present on every track
    - Must be a bare number (no `1/2`)
    - Must be identical for every track in a disc folder
    - Must equal the disc folder's number, with the same zero-padding
- `TRACKNUMBER` is present on every track
    - Must be a bare number
    - Must restart at `1` in each disc folder
    - Must run `1..N` within a disc folder with no gaps or duplicates
    - Must be zero-padded to the album's widest track number, counting every disc
- The `NN` prefix of each `NN - Title.flac` (or `.mp3`) filename must match its `TRACKNUMBER`
- CUE and LOG files are named after the `Album` tag (lossless only: a lossy album may not hold them, and `cleanup` deletes them)
    - Single-disc album: `<Album>.cue` and `<Album>.log`, in the album folder
    - Multi-disc album: `<Album> - Disc N.cue` and `<Album> - Disc N.log`, in each `Disc N` folder
    - At most one `.cue` and one `.log` per folder
    - The `Album` tag must have the same value across the album's tracks
- No tag may have leading or trailing whitespace, except one trailing space after an ellipsis (` ... `)


##### Classical

- Each album folder is named `[YYYY] Album (performance information)`
    - `YYYY` is the earliest `Year Recorded` tag
    - `Performance information` is built from the `Orchestra`, `Conductor`, and `Soloists` tags:
        | Tags present | Parenthetical |
        |---|---|
        | Orchestra | `(Orchestra)` |
        | Orchestra + Conductor | `(Orchestra with Conductor)` |
        | Orchestra + Soloist | `(Orchestra with Soloist)` |
        | Soloist | `(Soloist)` |
        | Orchestra + Conductor + Soloist | `(Orchestra with Conductor and Soloist)` |
        | Conductor + Soloist | `(Conductor with Soloist)` |
        - A performer combination not in this table is flagged, not renamed.
    - An ASCII `:` in the `ALBUM` tag is written as ` -` in the folder name
    - `Soloists` must be stored as `Last, First`, sorted alphabetically by last name, with exact duplicates removed
    - The standards in `Both Libraries` also apply
- Each track file is named `NN - Title.flac` where `Title` is the `TITLE` tag. A title too long is shortened to 200 bytes

##### Popular

- The folder layout is `Super-Genre/Genre/Artist/[Grouping]/[YYYY] Album`
- Every top-level folder must be one of the ten Super-Genres (defined in `config/library-schema.yml`)
- Every folder inside a Super-Genre must be one of that Super-Genre's allowed genres (defined in `config/library-schema.yml`)
- The optional Grouping folder, between the Artist folder and the album, must be one of `Studio`, `Live`, `Compilation`, `Box Set` (the `groupings` list in `config/library-schema.yml`)
- An album's `GENRE` tag must be one of the allowed genres for its Super-Genre (defined in `config/library-schema.yml`)
- Every album under an Artist folder must resolve to that folder's own name
- Each album must be either single-artist or a compilation
    - Single-artist: every track's `ARTIST` is the Artist folder name, and no track has an `ALBUMARTIST`
    - Compilation: every track's `ALBUMARTIST` is the Artist folder name
- Each album folder is named `[YYYY] ALBUM`
    - `[YYYY]` is the earliest `DATE` tag across the album's tracks
    - In the folder name, an ASCII `:` in the `ALBUM` tag is written as ` -`, and a `/` is written as `_`
    - Year-letter suffixes (`[1975a]`) are not allowed
    - Compound folders, chaining two dated releases, are not allowed
- `DATE` must be a plain four-digit year
- `ALBUM` must agree across an album's tracks
- `DATE` may differ between tracks, but the folder year must be the earliest `DATE`
- The `[YYYY] ALBUM` name must be unique for a given artist (keyed on `ALBUMARTIST`, or `ARTIST` where there is none)
- Multi-valued `ARTIST` and `ALBUMARTIST` are semicolon-delimited lists, each name sorted alphabetically
- Each track file is named `NN - Title.flac` (or `.mp3`), where `Title` is the `TITLE` tag. Any of `\ / : * ? " < > |` in the title becomes `_`, and a title too long is shortened to 200 bytes
- `GENRE`, `ARTIST`, `ALBUMARTIST`, `ALBUM`, and `TITLE` are TitleCased, except a name listed in `config/library-schema.yml`'s `titlecase_exceptions` (e.g. `ABBA`, `AC/DC`), which is left exactly as written
- Lossy only: every MP3 has an ID3v2.4 tag and no ID3v1 tag
- The standards in `Both Libraries` also apply

#### How fixes are applied

`live` mode applies every fix in the list below automatically, then writes a report (`standardize.csv` in `--output-dir`) of whatever is left needing human review. See "Reviewing reports" for what that file contains, then "Apply mode" for how to apply the fixes. If you would rather see everything before anything changes, run `dry-run` first: it runs the exact same checks as `live` but touches nothing, so its report includes rows a `live` run would have already fixed on its own.

The following violations are fixed automatically by `--mode live`, for both library types:
- A tag holding more than one raw value is collapsed into a single `; `-joined comment
- Soloists/Composer tag normalization (classical: each person reordered to "Last, First", sorted, duplicates removed) or `ARTIST`/`ALBUMARTIST` sorting (popular: semicolon list, each name sorted alphabetically -- no reordering to "Last, First")
- `GENRE`, `ARTIST`, `ALBUMARTIST`, `ALBUM`, `TITLE` TitleCased (popular only; `GENRE` only when doing so is what makes it valid -- an already-valid value like `R&B` is never touched; a name in `config/library-schema.yml`'s `titlecase_exceptions` is never touched either)
- Leading/trailing whitespace trimmed from every tag expected to hold a string, and from the album and artist folder names. One trailing space after an ellipsis is kept.
- Disc-folder renames
- Disc folder with no audio deleted
- Disc folders that hold audio renumbered `1..D` when their numbers have a gap (folder names, `DISCNUMBER`, and CUE/LOG names change together)
- `DISCNUMBER` set to match its folder
- Single-disc `DISCNUMBER`s removed
- `N/total` `DISCNUMBER` or `TRACKNUMBER` reduced to `N`
- Per-disc `TRACKNUMBER` renumbering
- `TRACKNUMBER` zero-padding with the matching file rename
- Track file renamed to `NN - Title` to match its `TRACKNUMBER` and `TITLE` tags, after the title is TitleCased (popular only). `dry-run` counts these in the log, and does not write them to the report
- Track filenames over 200 bytes without the extension are cut to 200 bytes and reported in the log.
- Empty non-disc subfolder deleted
- CUE/LOG renames
- Folder renamed to its derived name based on tags
- An MP3 tag that is not ID3v2.4 (ID3v2.3, or ID3v1 only), or an MP3 that still has an ID3v1 tag, rewritten as ID3v2.4 with its values kept and the ID3v1 tag removed (lossy only). `dry-run` counts these in the log, and does not write them to the report

Everything else is flagged for manual correction as a `blocked album`. An album is blocked by any of:
- a duplicate disc number (two folders for the same disc)
- a disc folder with no audio that holds a `.pdf`
- a gap or a duplicate in a disc's track numbers
- a disc folder with no `TRACKNUMBER` on any track
- a non-numeric `DISCNUMBER` or `TRACKNUMBER` (`A5`, `Two`); an `N/total` form like `5/12` is auto-fixed, not a block
- a `DISCNUMBER` that differs between tracks in the same disc folder
- a flattened multi-disc set: a `DISCNUMBER` of `2` or higher, or repeated track numbers, on an album with no matching disc folders
- loose audio files sitting beside a disc folder
- a combined-disc folder name (`Disc 1 - 2`, `Disc 1 & 2`)
- a non-disc subfolder that holds a file to keep (lossless: `.flac`, `.cue`, `.log`, `.pdf`; lossy: `.mp3`, `.pdf`)

#### Reviewing reports

`dry-run` and `live` write the same report, `standardize.csv` in `--output-dir`: one row per album that needs fixing. `dry-run` writes every such row, since nothing has been applied yet. A `live` run has already applied what it safely could, so its report only holds what is left (a subset of what `dry-run` would have written).

##### Both Libraries

Shared columns (both library types):
- `path` -- the album folder the row is about
- `type` -- cause of the problem: `album`, `genre-folder`, `grouping-folder`, `artist-folder`, `album-collision`
- `status` -- `planned` (can be fixed automatically) or `flagged` (requires review)
- `flag_reason` -- why the row needs a decision (blank for a `planned` row)
- `new_path` -- the album's folder path after the fix, when the fix is a move or rename

##### Classical

Columns beyond the shared ones:
- Observed: `year`, `album`, `orchestra`, `conductor`, `soloist`
- New/updated: `new_year`, `new_album`, `new_orchestra`, `new_conductor`, `new_soloist`, `new_performance_info`

The `new_*` columns are the values tag was resolved to. `new_path` is applied as a folder rename. To correct a tag itself across the library, use bulk retagging below.

**Bulk retagging**
A `dry-run` or `live` run also writes, next to `standardize.csv`:
- `standardize_albums.csv`
- `standardize_orchestras.csv`
- `standardize_conductors.csv`
- `standardize_soloists.csv`
- `standardize_composers.csv`
- `standardize_arrangers.csv`
- `standardize_genres.csv`

Each holds the distinct values of that tag, with a blank `new_*` column to fill in.

##### Popular

Columns beyond the shared ones:
- Observed: `super_genre`, `genre_folder`, `genre_tag`, `artist`, `album_artist`, `grouping`, `date`, `album`, `discnumber`, `tracknumber`
- New/updated: `new_super_genre`, `new_genre_folder`, `new_genre_tag`, `new_artist`, `new_album_artist`, `new_grouping`, `new_date`, `new_album`, `new_discnumber`, `new_tracknumber`

The `new_*` columns are the new tag values to be applied. `new_path` is applied as a folder rename. To correct a tag itself across the library, use bulk retagging below.

A `genre-folder` or `grouping-folder` problem is written once per album, so every row you review is still one album.

An `artist-folder` row is an album whose own `ARTIST`/`ALBUMARTIST` disagrees with its folder. An `album-collision` row is two albums resolving to the same name. Apply these fixes the same way any as other album row: fill in `new_path`, or `new_artist`/`new_album_artist` for an identity fix.

**Bulk retagging**
A `dry-run` or `live` run also writes, next to `standardize.csv`:
- `standardize_genres.csv`
- `standardize_artists.csv` (pools every distinct value of `ARTIST` and `ALBUMARTIST`)
- `standardize_albums.csv`
- `standardize_titles.csv`

Each holds the distinct values of that tag, with a blank `new_*` column to fill in.

#### Apply mode

`--mode apply --file-list <path>` accepts either kind of file "Reviewing reports" describes. Which one is auto-detected from its columns:
- A **report** (from `dry-run` or `live`): applies every row marked `planned`, then skips the rest.
- A **bulk-retag CSV** (with its `new_*` column filled in): rewrites the matching tag on every audio file (FLAC or MP3, per `--library-format`) under `--dir` in place, then re-runs `live`'s automatic fixes on any album it touched, since a changed tag can change that album's derived folder name.

To apply a report:
1. Review every row whose `status` is `flagged`.
2. Fill in whichever applies:
    - `new_path` directly
    - `new_artist`/`new_album_artist` for an identity fix
    - `new_grouping` for a `grouping-folder` row
3. Set `status` to `planned`. Anything not `planned` is skipped.

To apply a bulk-retag CSV, just fill in `new_*` next to the values you want changed and feed the file back in.

On a large library, most of a run is re-confirming albums that need nothing. `--scope-file` takes a previous report and checks only the album folders its rows point at -- see "Speed on a large library" below.

#### Speed on a large library

- `--jobs N` (default 6) analyzes albums in parallel
- `--album-list-out path.txt` writes the discovered album folder paths, one per line
- `--album-list path.txt` on a later run reads that file and skips the discovery walk of `--dir`
- `--scope-file path.csv` takes a previous report from this same command (`dry-run` or a `live` run's leftover-review CSV) and replaces the walk over `--dir` with just the album folders its rows point at -- `path` is always an album folder, in either library type's report, so this works the same way for both. Run an occasional plain walk (no `--scope-file`) to catch anything elsewhere in the library

#### Arguments

- `--library-type` -- `classical` or `popular` (required). Selects the schema and the rules above.
- `--library-format` -- `lossless` (FLAC files) or `lossy` (MP3 files). Required with `--library-type popular`. With `--library-type classical` only `lossless` is accepted, and it is the default.
- `--mode` -- `dry-run`, `live`, or `apply` (required). See the mode descriptions above.
- `--dir` -- Library folder to scan. Required for `--mode dry-run` and `--mode live`, for a bulk-retag `--mode apply`, and for any popular `--mode apply`.
- `--output-dir` -- Folder for `standardize.csv` and the bulk-retag CSVs (default: the library root). With `dry-run` the report is the full plan; with `live`, or a bulk-retag apply, it is the leftover items that still need manual review.
- `--file-list` -- Required for `--mode apply`: either a previous report with `planned` rows filled in, or one of its bulk-retag companion CSVs (`original_*`/`new_*` columns) -- auto-detected.
- `--scope-file` -- With `--mode dry-run` or `--mode live`: a CSV (typically a previous report from this same command) whose rows replace the walk over `--dir`. Not with `--mode apply`.
- `--jobs` -- Parallel threads (default 6). `--jobs 1` runs serially.
- `--album-list-out` -- Write the discovered album folder paths, one per line, to this file.
- `--album-list` -- Read album folder paths from this file and skip the discovery walk.

### Catalog

Build or update an inventory of every track in a directory, reading the canonical tags already on each file. For popular, `--library-format` picks the copy of the library: FLAC files (lossless) or MP3 files (lossy). Each copy needs its own database.

```bash
python src/tagger.py \
    catalog \
    --library-type {classical, popular} \
    [--library-format {lossless, lossy}] \
    --dir "path/to/music/library" \
    --db {classical, popular, lossy}-catalog.db \
    [--prune]
```

Example, the Lossy library in Docker:

```bash
python /workspace/src/tagger.py catalog --library-type popular --library-format lossy --dir /music/Lossy --db /music/Lossy/catalog-lossy.db --prune
```

This will:
- Scan the directory recursively for FLAC files (`lossless`) or MP3 files (`lossy`)
- Read the fields for this `--library-type` directly from each file
- Record `audio_md5` for every track, a checksum of its audio that tag edits, renames, and moves do not change. Two files with the same audio each keep their own row:
    - FLAC: the checksum of the decoded audio that the encoder stored in the file. A file missing it (all zeros) is repaired: the real checksum is computed and written into the file
    - MP3: an MD5 of the file's audio bytes, with its ID3v2, APEv2, and ID3v1 tags left out. Computing it reads the whole file, so it is stored in the database and reused while the file's size and modification time are unchanged. The first run on a library hashes every file and takes much longer than later runs; it saves its progress as it goes, so an interrupted run keeps most of its work
- Add or update one row per file in the SQLite database and the XLSX export. `last_seen` is the time of the run, in UTC
- Refuse to run if the database was built for the other `--library-type` or the other `--library-format`
- With `--prune`, delete any row not seen in this scan (use it only when `--dir` is the whole library)
- Write reports to `--output-dir`:
    - `catalog_missing_checksums.csv`: each FLAC that was missing its checksum, and whether it was repaired
    - `catalog_missing_values.csv`: each track with a missing or blank tag
    - A report with nothing to list is not written, and an old copy is removed

The SQLite database has one `tracks` table, one row per file, keyed on `path`, with an indexed `audio_md5` column, a `last_seen` timestamp, and one column per catalog field for this `--library-type`. A `meta` table records the library type and format. A Lossy database also has an `identity_cache` table holding each MP3's stored checksum. The XLSX export always has a `Tracks` tab mirroring the `tracks` table, plus summary tabs that differ by library:

For `--library-type classical`:
- Summary tab: `Unique Works`, one row per distinct combination of `Composer`, `Genre`, `Arranger`, `Work`, `Work Number`, `InitialKey`, `Catalog #`, `Opus`, `Opus Number`, `Epithet`, and `Movement`

For `--library-type popular`:
- Summary tabs: `Unique Genres`, `Unique Artists`, `Unique Dates`, `Unique Albums`, and `Unique Titles`, each a single sorted column of distinct tag values
- `Unique Artists` pools `ARTIST` and `ALBUMARTIST` into one column

Arguments:
- `--library-type`: `classical` or `popular` (required)
- `--library-format`: `lossless` (FLAC files) or `lossy` (MP3 files). Required with `popular`. With `classical` only `lossless` is accepted, and it is the default
- `--dir`: Directory containing music files (required)
- `--db`: filename for the SQLite catalog database and XLSX export (required)
- `--prune`: Remove rows for tracks no longer found in `--dir`
- `--output-dir`: Folder for the reports (default: the library root -- the folder holding the Super-Genre folders for popular, found from `--dir`; `--dir` itself for classical)
- `--jobs`: Parallel threads for reading files (default 6). `--jobs 1` runs serially
- `--rehash`: MP3 only. Compute every file's checksum again instead of reusing stored ones

### Mirror
Determine what content the Lossy library holds, via flag `--lossy-holds`:
    - `all`: an exact mirror of the Lossless library, where each Lossy album that is not a mirror of its Lossless album is deleted and converted again from the FLAC files
    - `unique`: only the albums that Lossless does not have, where each Lossy album that has a Lossless album is deleted

`mirror` compares the two libraries by exact album path, from their catalog databases. Catalog both libraries first (`catalog --prune`). With `--lossy-holds all`, also run `cleanup` and `standardize` on Lossy before its catalog, so the catalogs describe the libraries as they are.

```bash
python src/tagger.py \
    mirror \
    --library-type popular \
    --lossy-holds {all, unique} \
    --mode {dry-run, live} \
    --dir path/to/Lossy \
    --lossless-root path/to/Lossless \
    [--lossless-catalog path/to/catalog.db] \
    [--lossy-catalog path/to/catalog.db] \
    [--output-dir path/to/reports] \
    [--check-catalog] \
    [--file-list-out path/to/new_files.txt] \
    [--album-list-out path/to/new_albums.txt] \
    [--jobs 3]
```

Example, a dry run of one Super-Genre in Docker, with the reports in their own folder:

```bash
python /workspace/src/tagger.py mirror \
    --library-type popular \
    --lossy-holds unique \
    --mode dry-run \
    --dir "/music/Lossy/Electronic" \
    --lossless-root /music/Lossless \
    --output-dir "/music/mirror-reports/Electronic"
```

Both values read both libraries from their catalog databases (`catalog.db` in each library root, unless `--lossless-catalog` or `--lossy-catalog` is given). 

#### `--lossy-holds all`

An album is a mirror when the Lossy album at the same relative path has:

- the same disc folders and the same audio file names as the Lossless album, with only the extension different (`.flac` and `.mp3`)
- identical values for the eight catalog tags (`artist`, `album_artist`, `album`, `title`, `date`, `genre`, `track_number`, `disc_number`) in every paired track.

This will:

- List every Lossless album that is not a mirror, with its reasons: `no-lossy-album`, `missing-track`, `extra-track`, `tag-differs`
- With `--mode live`, replace each of those albums, one at a time:
    - Refuse the album when the Lossless album holds no FLAC file, or when the Lossy catalog and the Lossy folder disagree on the number of audio files (the catalog is out of date). A refused album is left as it is
    - Delete the old Lossy album for good, and its rows in the Lossy catalog
    - Convert the album again from its FLAC files (LAME V0, ID3v2.4 tags carried over from the FLAC file, no cover art), with the same folder path, disc folders, and file names. Copy its `.pdf`, `README.txt`, and `Setlist Info.txt` files. A finished MP3 is left alone, so a run that stopped can be started again: the old album's catalog rows are already gone, so the next run converts the rest
    - Leave the Lossy catalog to be rebuilt: run `cleanup`, `standardize`, and `catalog` on the Lossy library afterward
- Never delete a Lossy album that has no Lossless album at its path

Reports, written to `--output-dir` (default: the Lossy library root):

- `mirror.csv` -- one row per Lossless album that is not a mirror: `album`, `lossless_path`, `lossy_path`, `reason`, `lossless_tracks`, `lossy_tracks`, `missing_tracks` and `extra_tracks` (file names, joined with ` | `), `tag_differences` (each track, and the differing tags), and `notes` (why a live run refused or did not finish the album). After `live`, only the albums that were not finished are left
- `mirror_done.csv` (live only) -- the albums this run finished: `album`, `lossy_path`, `tracks_converted`, `tracks_skipped`, `extras_copied`

#### `--lossy-holds unique`

A Lossy album is redundant when the Lossless library has an album at the same relative path.

This will:

- List every redundant Lossy album
- With `--mode live`, delete the redundant albums, one at a time
- Before the delete, copy the Lossy `catalog.db` and its workbook to `catalog.db.before-mirror` and `catalog.xlsx.before-mirror` in the same folder
- After the delete, shrink the Lossy `catalog.db` and build the whole Lossy workbook again from the database, so no `catalog` run is needed.

Reports, written to `--output-dir` (default: the Lossy library root):

- `mirror.csv` -- one row per redundant Lossy album, with the columns above. `reason` is `redundant`, and `lossless_tracks`, `lossy_tracks`, and `notes` are filled. After `live`, only the albums that were not deleted are left, with the reason in `notes`
- `mirror_done.csv` (live only) -- the albums this run deleted: `album`, `lossy_path`, `tracks_deleted`

#### Reports of both values

- `mirror_lossy_only_lossless_artist.csv` -- Lossy albums with no Lossless album at the same path, by an artist that Lossless has (the Artist folder name, compared as NFC text): `lossy_path`, `artist`, `track_count`. Nothing is done to them. With `--lossy-holds unique` these are the unique albums
- `mirror_lossy_only_unique_artist.csv` -- the same, for an artist that Lossless does not have
- `mirror_catalog_check.csv` (with `--check-catalog`) -- see below

Modes:

- `dry-run` -- compare and write the reports. Nothing changes
- `live` -- do the work of the chosen `--lossy-holds` value, and write the reports of what is left

Arguments:

- `--library-type` -- `popular` (required; `mirror` refuses `classical`)
- `--lossy-holds` -- `all` or `unique` (required). See above
- `--mode` -- `dry-run` or `live` (required)
- `--dir` -- The Lossy folder to work on: the whole Lossy library, or one Super-Genre folder (required). The Lossy root is found from it. With one Super-Genre, only the albums below it are compared
- `--lossless-root` -- The Lossless library folder (required)
- `--lossless-catalog` -- The Lossless catalog database (default: `catalog.db` in `--lossless-root`)
- `--lossy-catalog` -- The Lossy catalog database (default: `catalog.db` in the Lossy library root)
- `--output-dir` -- Folder for the reports (default: the Lossy library root)
- `--check-catalog` -- At the end, list the `.mp3` files under the Lossy library root and compare them with the tracks of the Lossy catalog, by name only (no file is opened). Writes `mirror_catalog_check.csv`: `path` and `problem` (`on-disk-not-in-catalog` or `in-catalog-not-on-disk`). With `--lossy-holds all` and `--mode live`, converted albums show as `on-disk-not-in-catalog` until `catalog` runs
- `--file-list-out` -- With `--lossy-holds all` and `--mode live`: write the path of every MP3 the run converted, one per line. Pass it to `cleanup --file-list`
- `--album-list-out` -- With `--lossy-holds all` and `--mode live`: write the folder of every album the run converted, one per line. Pass it to `standardize --album-list`
- `--jobs` -- With `--lossy-holds all`: tracks converted at the same time (default: 3)

## Testing
The codebase includes comprehensive unit tests using pytest. Tests cover:

- Tag parsing from file paths and FLAC metadata
- Album metadata extraction from paths and tags
- Track metadata parsing including:
  - Movement parsing
  - Epithet extraction 
  - Opus/catalog number handling
  - Key signature detection
  - Work and movement titles
- Error handling and edge cases
- DataFrame operations

Run tests with:
```bash
pytest
```
