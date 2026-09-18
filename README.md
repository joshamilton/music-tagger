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
python /workspace/src/tagger.py standardize --library-type popular --mode live --dir /music/{classical, popular}/ --output-file /music/{classical, popular}/standardize-popular.csv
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
- `Date`: Recording year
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

Has three modes, selected with `--mode`:
- `dry-run`: writes one row per album that needs fixing, and changes nothing.
- `live`: applies automatic fixes, then writes a report of what is left for manual review (a subset of what `dry-run` writes).
- `apply`: applies the rows from a `--file-list` you reviewed and marked `planned`.

```bash
# dry-run
python src/tagger.py standardize \
    --library-type {classical, popular} \
    --mode dry-run \
    --dir path/to/library \
    --output-file report.csv

# live
python src/tagger.py standardize \
    --library-type {classical, popular} \
    --mode live \
    --dir path/to/library \
    --output-file report.csv

# apply
python src/tagger.py standardize \
    --library-type {classical, popular} \
    --mode apply \
    --file-list report.csv
```

`live` mode will automatically update the library to comply with the following standards, and flag items which require manual review and correction:

#### Standards

##### Both Libraries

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
- No tag may have leading or trailing whitespace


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
    - An ASCII `:` in the `ALBUM` tag is written as ` -` in the folder name
    - Year-letter suffixes (`[1975a]`) are not allowed
    - Compound folders, chaining two dated releases, are not allowed
- `DATE` must be a plain four-digit year
- `ALBUM` and `DATE` must agree across an album's tracks
- The `[YYYY] ALBUM` name must be unique for a given artist (keyed on `ALBUMARTIST`, or `ARTIST` where there is none)
- Multi-valued `ARTIST` and `ALBUMARTIST` are semicolon-delimited lists, each name sorted alphabetically
- `GENRE`, `ARTIST`, `ALBUMARTIST`, `ALBUM`, and `TITLE` are TitleCased, except a name listed in `config/library-schema.yml`'s `titlecase_exceptions` (e.g. `ABBA`, `AC/DC`), which is left exactly as written
- The standards in `Both Libraries` also apply

#### How fixes are applied

`live` mode applies every fix in the list below automatically, then writes a report to `--output-file` of whatever is left needing human review. See "Reviewing reports" for what that file contains, then "Apply mode" for how to apply the fixes. If you would rather see everything before anything changes, run `dry-run` first: it runs the exact same checks as `live` but touches nothing, so its report includes rows a `live` run would have already fixed on its own.

The following violations are fixed automatically by `--mode live`, for both library types:
- A tag holding more than one raw value is collapsed into a single `; `-joined comment
- Soloists/Composer tag normalization (classical: each person reordered to "Last, First", sorted, duplicates removed) or `ARTIST`/`ALBUMARTIST` sorting (popular: semicolon list, each name sorted alphabetically -- no reordering to "Last, First")
- `GENRE`, `ARTIST`, `ALBUMARTIST`, `ALBUM`, `TITLE` TitleCased (popular only; `GENRE` only when doing so is what makes it valid -- an already-valid value like `R&B` is never touched; a name in `config/library-schema.yml`'s `titlecase_exceptions` is never touched either)
- Leading/trailing whitespace trimmed from every tag expected to hold a string, and from the album folder name (Artist folder name too, for popular)
- Disc-folder renames
- `DISCNUMBER` set to match its folder
- Single-disc `DISCNUMBER`s removed
- `N/total` `DISCNUMBER` or `TRACKNUMBER` reduced to `N`
- Per-disc `TRACKNUMBER` renumbering
- `TRACKNUMBER` zero-padding with the matching file rename
- Empty non-disc subfolder deleted
- CUE/LOG renames
- Folder renamed to its derived name based on tags

Everything else is flagged for manual correction as a `blocked album`. An album is blocked by any of:
- a gap or a duplicate in a disc's track numbers
- a disc folder with no `TRACKNUMBER` on any track
- a non-numeric `DISCNUMBER` or `TRACKNUMBER` (`A5`, `Two`); an `N/total` form like `5/12` is auto-fixed, not a block
- a `DISCNUMBER` that differs between tracks in the same disc folder
- a flattened multi-disc set: a `DISCNUMBER` of `2` or higher, or repeated track numbers, on an album with no matching disc folders
- loose audio files sitting beside a disc folder
- a combined-disc folder name (`Disc 1 - 2`, `Disc 1 & 2`)
- a non-disc subfolder that holds a `.flac`/`.cue`/`.log`/`.pdf`

#### Reviewing reports

`dry-run` and `live` write the same report to `--output-file`: one row per album that needs fixing. `dry-run` writes every such row, since nothing has been applied yet. A `live` run has already applied what it safely could, so its report only holds what is left (a subset of what `dry-run` would have written).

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
A `dry-run` or `live` run also writes, next to `--output-file`:
- `{stem}_albums.csv`
- `{stem}_orchestras.csv`
- `{stem}_conductors.csv`
- `{stem}_soloists.csv`
- `{stem}_composers.csv`
- `{stem}_arrangers.csv`
- `{stem}_genres.csv`

Each holds the distinct values of that tag, with a blank `new_*` column to fill in.

##### Popular

Columns beyond the shared ones:
- Observed: `super_genre`, `genre_folder`, `genre_tag`, `artist`, `album_artist`, `grouping`, `date`, `album`, `discnumber`, `tracknumber`
- New/updated: `new_super_genre`, `new_genre_folder`, `new_genre_tag`, `new_artist`, `new_album_artist`, `new_grouping`, `new_date`, `new_album`, `new_discnumber`, `new_tracknumber`

The `new_*` columns are the new tag values to be applied. `new_path` is applied as a folder rename. To correct a tag itself across the library, use bulk retagging below.

A `genre-folder` or `grouping-folder` problem is written once per album, so every row you review is still one album.

An `artist-folder` row is an album whose own `ARTIST`/`ALBUMARTIST` disagrees with its folder. An `album-collision` row is two albums resolving to the same name. Apply these fixes the same way any as other album row: fill in `new_path`, or `new_artist`/`new_album_artist` for an identity fix.

**Bulk retagging**
A `dry-run` or `live` run also writes, next to `--output-file`:
- `{stem}_genres.csv`
- `{stem}_artists.csv` (pools every distinct value of `ARTIST` and `ALBUMARTIST`)
- `{stem}_albums.csv`
- `{stem}_titles.csv`

Each holds the distinct values of that tag, with a blank `new_*` column to fill in.

#### Apply mode

`--mode apply --file-list <path>` accepts either kind of file "Reviewing reports" describes. Which one is auto-detected from its columns:
- A **report** (from `dry-run` or `live`): applies every row marked `planned`, then skips the rest.
- A **bulk-retag CSV** (with its `new_*` column filled in): rewrites the matching tag on every FLAC file under `--dir` in place, then re-runs `live`'s automatic fixes on any album it touched, since a changed tag can change that album's derived folder name.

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
- `--mode` -- `dry-run`, `live`, or `apply` (required). See the mode descriptions above.
- `--dir` -- Library folder to scan. Required for `--mode dry-run` and `--mode live`, and for a bulk-retag `--mode apply`.
- `--output-file` -- Report CSV path. Required for `--mode dry-run` and `--mode live`, and for a bulk-retag `--mode apply` (popular). With `dry-run` it is the full plan; with `live`, or a bulk-retag apply, it is the leftover items that still need manual review.
- `--file-list` -- Required for `--mode apply`: either a previous report with `planned` rows filled in, or one of its bulk-retag companion CSVs (`original_*`/`new_*` columns) -- auto-detected.
- `--scope-file` -- With `--mode dry-run` or `--mode live`: a CSV (typically a previous report from this same command) whose rows replace the walk over `--dir`. Not with `--mode apply`.
- `--jobs` -- Parallel threads (default 6). `--jobs 1` runs serially.
- `--album-list-out` -- Write the discovered album folder paths, one per line, to this file.
- `--album-list` -- Read album folder paths from this file and skip the discovery walk.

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
