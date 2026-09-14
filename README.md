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
- `convert`: Converts high-resolution FLAC files to 16-bit 44 kHz
- `remove_flac`: Removes FLAC, log, cue, files after converting an album to MP3
- `cleanup`: Strips all tags disallowed by the tag/field schema from `config/library-schema.yml`.

### Mode-dependent behavior:
Behavior of these commands depends on the `--library-type` flag.
- `catalog`: Builds a database and XLSX catalog of every tagged track
- `standardize`: Brings folder and tag structure into compliance with my personal standards, and flags items which require manual review and correction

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
- `Date`: Recording year
- `Album`: Full album title
- `DiscNumber`: For multi-disc sets
- `TrackNumber`: Position on disc
- `Title`: Title of the song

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
Remove non-music files and strip all tags disallowed by the tag/field schema from `config/library-schema.yml`.

```bash
python src/tagger.py \
    cleanup \
    --library-type {classical, popular} \
    --dir path/to/music/files \
    [--dry-run]
```

This will:

- Strip any FLAC tag not on the allowed list for this `--library-type`
- Find and remove files that are not FLAC, CUE, LOG, PDF, README.txt, or Setlist Info.txt
- Rename a file with an uppercase extension (.FLAC, .LOG) to lowercase
- Add a default padding block so later tag writes stay fast
- Write `rename.txt`, `delete.txt`, `busy.txt`, `tags.csv`, and `padding.csv` to `--dir`, listing what was changed (or, with `--dry-run`, what would be changed)

#### Speed on a large library

- `--jobs N` (default 6) scans and fixes FLAC files in parallel, and renames/deletes non-music files in parallel
- `--file-list-out path.txt` writes every file path found this run, one per line
- `--file-list path.txt` on a later run reads that file and skips the discovery walk of `--dir`. Since it's a snapshot of what the tree looked like when it was written, a file added to the library afterward won't be seen until a plain walk (no `--file-list`) is run again

Arguments:
- `--library-type`: `classical` or `popular` (required)
- `--dir`: Directory to scan for files (required)
- `--dry-run`: Generate a report without making changes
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

### Convert
Convert FLAC files that are not already 16-bit 44 kHz to 16-bit 44 kHz. Supports an overwrite option and dry-run reports.

```bash
python src/tagger.py \
    convert \
    --library-type {classical, popular} \
    --dir path/to/music/files \
    [--dry-run] [--overwrite]
```

Or convert from a previously generated file list:

```bash
python src/tagger.py \
    convert \
    --library-type {classical, popular} \
    --file-list convert.csv \
    [--overwrite]
```

Arguments:
- `--library-type`: `classical` or `popular` (required; no effect on this command)
- `--dir`: Directory to scan for FLAC files (must specify `--dir` or `--file-list`)
- `--file-list`: CSV of files to convert (must specify `--dir` or `--file-list`)
- `--dry-run`: Generate a report of files to convert without converting
- `--overwrite`: Overwrite the original files after conversion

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
Brings folder and tag structure into compliance with my personal standards, and flags items which require manual review and correction.

Has three modes:
- Live: `--dir --output-file report.csv`. Applies as many fixes as possible, then writes a report of the items it could not fix (a subset of what `--dry-run` writes), for review.
- Report: `--dir --dry-run --output-file report.csv`. Writes one row per planned or flagged item and changes nothing.
- Apply: `--file-list report.csv`. Applies the rows you reviewed and marked `planned`.

```bash
# Live
python src/tagger.py standardize \
    --library-type {classical, popular} \
    --dir path/to/library \
    --output-file report.csv

# Report
python src/tagger.py standardize \
    --library-type {classical, popular} \
    --dir path/to/library \
    --dry-run \
    --output-file report.csv

# Apply
python src/tagger.py standardize \
    --library-type {classical, popular} \
    --file-list report.csv
```

This will automatically update the library to comply with the following standards, and flag items which require manual review and correction:

#### Both Libraries

- An album folder must contain no subfolders OR two more more `Disc` subfolders
- Every subfolder of an album folder is a disc folder named exactly `Disc NN`
    - `NN` must be zero-padded to the digit width of the highest disc number
    - Disc numbers must run `1..D` with no gaps
    - Trailing subtitles are not allowed
- A `Disc` folder must contain `.flac`/`.cue`/`.log`/`.pdf`
- A single lone `Disc` folder is not allowed
- Non-disc subfolders are not allowed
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
- The `NN` prefix of each `NN - Title.flac` filename must match its `TRACKNUMBER`
- CUE and LOG files are named after the `Album` tag
    - Single-disc album: `<Album>.cue` and `<Album>.log`, in the album folder
    - Multi-disc album: `<Album> - Disc N.cue` and `<Album> - Disc N.log`, in each `Disc N` folder
    - At most one `.cue` and one `.log` per folder
    - The `Album` tag must have the same value across the album's tracks


#### Classical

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

**Report columns**
- `path`
- `original_name` / `new_name`
- `type`: `disc`, `album` , `file`
- `status`: `planned`, `flagged`, `skipped` 
- `flag_reason`

To run `apply` mode:
1. Review every row whose `status` is empty, `planned`, or `flagged`
2. Edit `new_name` where needed; set `status` to `planned` for the ones to apply. Anything not `planned` is skipped.

**Bulk retagging**
A `--dry-run` or a live run also writes, next to `--output-file`:
- `{stem}_albums.csv`
- `{stem}_orchestras.csv`
- `{stem}_conductors.csv`
- `{stem}_soloists.csv` 
Each holds the distinct values of that tag. Review and update, and apply the updates with `--file-list`. Any album with at least one changed file is then re-standardized to match its new tags.

#### Popular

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
    - An ASCII `:` in the `ALBUM` tag is written as ` -` in the folder name
    - Year-letter suffixes (`[1975a]`) are not allowed
    - Compound folders, chaining two dated releases, are not allowed
- `DATE` must be a plain four-digit year
- `ALBUM` and `DATE` must agree across an album's tracks
- The `[YYYY] ALBUM` name must be unique for a given artist (keyed on `ALBUMARTIST`, or `ARTIST` where there is none)
- `ARTIST`, `ALBUMARTIST`, and `ALBUM` tags, and Artist and album folder names, must have no leading or trailing whitespace
- The standards in `Both Libraries` also 

**Report columns**
- `type`: `album`, `genre-folder`, `grouping-folder`, `artist-folder`, `album-collision`
- `path`
- `status` (`planned` / `flagged`)
- `flag_reason`
- current state: `super_genre`, `genre_folder`, `genre_tag`, `album_tag`, `date_tag`, `discnumber_observed`, `tracknumber_observed`, `artist`, `album_artist`, `grouping`
- targets: `new_super_genre`, `new_genre_folder`, `new_grouping`, `new_artist`, `new_albumartist`, `new_album`, `new_path`

To run `apply` mode:
1. Review every row whose `status` is `flagged`
2. Pick a value (`new_grouping`, or `new_artist` vs `new_albumartist` for the artist case) and set `status` to `planned`. Anything not `planned` is skipped.

On a large library, most of a run is re-confirming albums that need nothing. `--scope-file` takes a previous report and checks only the album folders its rows point at -- see "Speed on a large library" below.

#### How fixes are applied
The following violations are fixed automatically:
- Disc-folder renames
- `DISCNUMBER` set to match its folder
- Single-disc `DISCNUMBER`s removed
- `N/total` `DISCNUMBER` or `TRACKNUMBER` reduced to `N`
- Per-disc `TRACKNUMBER` renumbering
- `TRACKNUMBER` zero-padding with the matching file rename
- Empty non-disc subfolder deleted
- CUE/LOG renames
- leading/trailing whitespace trimmed
- Folder renamed to its derived name based on tags
- `TRACKNUMBER` zero-padding is applied
Everything else is flagged for manual correction as a `blocked album`. See next section. A live run writes every still-flagged item to `--output-file` in the same format as `--dry-run`, so the file can be edited and fed back through `--file-list`.

**Blocked albums**
An album is blocked by any of:
- a gap or a duplicate in a disc's track numbers
- a disc folder with no `TRACKNUMBER` on any track
- a non-numeric `DISCNUMBER` or `TRACKNUMBER` (`A5`, `Two`); an `N/total` form like `5/12` is auto-fixed, not a block
- a `DISCNUMBER` that differs between tracks in the same disc folder
- a flattened multi-disc set: a `DISCNUMBER` of `2` or higher, or repeated track numbers, on an album with no matching disc folders
- loose audio files sitting beside a disc folder
- a combined-disc folder name (`Disc 1 - 2`, `Disc 1 & 2`)
- a non-disc subfolder that holds a `.flac`/`.cue`/`.log`/`.pdf`

#### Speed on a large library

- `--jobs N` (default 6) analyzes albums in parallel
- `--album-list-out path.txt` writes the discovered album folder paths, one per line
- `--album-list path.txt` on a later run reads that file and skips the discovery walk of `--dir`
- `--scope-file path.csv` takes a previous report from this same command (`--dry-run` or a live run's leftover-review CSV) and replaces the walk over `--dir` with just the album folders its rows point at. In classical's report, that means resolving each row's `path`/`original_name`/`type` back to the album folder it belongs to; in popular's report, each row's `path` is already a usable scan root. Run an occasional plain walk (no `--scope-file`) to catch anything elsewhere in the library

#### Arguments

- `--library-type`: `classical` or `popular` (required). Selects the schema and the rules above
- `--dir`: Library folder to scan. Required for a live run and for `--dry-run`
- `--dry-run`: Write the full report and change nothing. Requires `--output-file`
- `--output-file`: Report CSV path. Required with `--dry-run` and for a live run. With `--dry-run` it is the full plan. On a live run it is the leftover items that still need manual review
- `--file-list`: Apply a reviewed report CSV (both libraries), or a reviewed tag CSV (classical only for now). A rename-plan apply writes no report; a classical tag CSV apply writes one, like a live run, so it also needs `--output-file`
- `--scope-file`: Either library type, with `--dry-run` or a bare `--dir` live run: a CSV (typically a previous report from this same command) whose rows replace the walk over `--dir`. Not with `--file-list`
- `--jobs`: Parallel threads (default 6). `--jobs 1` runs serially
- `--album-list-out`: Write the discovered album folder paths, one per line, to this file
- `--album-list`: Read album folder paths from this file and skip the discovery walk

### Catalog

Build or update an inventory of every FLAC track in a directory, reading the canonical tags already on each file:

```bash
python src/tagger.py \
    catalog \
    --library-type {classical, popular} \
    --dir "path/to/music/library" \
    --db {classical, popular}-catalog.db \
    [--prune]
```

This will:
- Scan the directory recursively for FLAC files
- Read the fields for this `--library-type` directly from each file
- Repair any file that's missing an audio checksum
- Add or update one row per track in the SQLite database and the XLSX export
- Key every track on `audio_md5`, a checksum of the decoded audio
- Write `missing_checksums.csv` next to `--db` if any checksums were missing 
- Write `duplicates.csv` if two files share real identical audio
- Refuse to run if the database was built for the other `--library-type`
- With `--prune`, delete any row not seen in this scan

The SQLite database has one `tracks` table, keyed on `audio_md5`, with a `path` column, a `last_seen` timestamp, and one column per catalog field for this `--library-type`. The XLSX export always has a `Tracks` tab mirroring that table, plus summary tabs that differ by library:

For `--library-type classical`:
- Summary tab: `Unique Works`, one row per distinct combination of `Composer`, `Genre`, `Arranger`, `Work`, `Work Number`, `InitialKey`, `Catalog #`, `Opus`, `Opus Number`, `Epithet`, and `Movement`

For `--library-type popular`:
- Summary tabs: `Unique Genres`, `Unique Artists`, `Unique Dates`, `Unique Albums`, and `Unique Titles`, each a single sorted column of distinct tag values
- `Unique Artists` pools `ARTIST` and `ALBUMARTIST` into one column

If any checksums were missing, `catalog` also writes `missing_checksums.csv` in the same directory as `--db`; if any genuine audio duplicates were found, it writes `duplicates.csv` there too (see "Track identity" above for both).

Arguments:
- `--library-type`: `classical` or `popular` (required)
- `--dir`: Directory containing music files (required)
- `--db`: filename for the SQLite catalog database and XLSX export (required)
- `--prune`: Remove rows for tracks no longer found in `--dir`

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
