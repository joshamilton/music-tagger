# Custom Tagging of Classical Music Files
Copyright (c) 2024, Joshua J. Hamilton  
Email: <joshamilton@gmail.com>  
URL: <https://www.linkedin.com/in/joshamilton/>  
URL: <https://github.com/joshamilton/>  
All rights reserved.

A command-line utility for managing metadata tags in classical music FLAC files, plus related collection-maintenance commands. This tool helps maintain consistent tagging across your classical music collection by extracting information from file paths and existing tags.

The tool was written to reflect my personal idiosyncrasies in tagging classical music, so it is probably not suitable for general use.

Every command takes a `--library-type` flag (`classical` or `popular`). Most of the tool is classical-only; `cleanup`, `catalog`, and `standardize` also handle a separate popular-music FLAC library, which has its own smaller tag set. See "Library type" and "Popular music library" under Usage.

## Features
- Reads existing FLAC metadata tags and file path information
- Extracts structured information including:
  - Composer
  - Album
  - Year Recorded
  - Orchestra
  - Conductor
  - Soloists
  - Genre
  - DiscNumber and TrackNumber
  - Work metadata (opus numbers, catalog numbers, keys, etc.)
- Supports batch updates from Excel files
- Preserves unicode characters in tags
- Tracks successful and failed tag operations
- Cleans up non-music files and normalizes extensions
- Removes FLAC, log, cue, and image/playlist files after converting an album to MP3
- Converts high-resolution FLAC files to 16-bit 44 kHz
- Organizes album directories (Scans.pdf, disc folders, cleanup)
- Standardizes album and disc folder names, renames CUE/LOG files to match the `Album` tag, and normalizes the `DiscNumber` and `TrackNumber` tags
- For the popular library, checks and fixes where an album's `GENRE` tag disagrees with the `Super-Genre/Genre` folder layout, where a Grouping folder isn't on the allowed list, where `ARTIST` / `ALBUMARTIST` tags or Artist folders don't follow the layout rules, where an album folder name isn't the derived `[earliest DATE] ALBUM`, and where a `DATE` + `ALBUM` combination isn't unique for an artist
- Builds a database and XLSX catalog of every tagged track, keyed on audio content so it survives renames
- Writes a timestamped log file for every command, alongside the usual on-screen progress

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
The fields below are the classical schema. Both schemas (classical and
popular) live in `config/library-schema.yml`; commands pick one with the
`--library-type` flag (see "Library type" and "Popular music library"
under Usage).

`write` writes each non-empty Excel column as a FLAC Vorbis comment using these exact field names:

## Work Metadata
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

## Recording Metadata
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

## Usage
All commands are invoked through `python src/tagger.py <command> ...`.

```bash
python src/tagger.py --help
python src/tagger.py <command> --help
```

### Library type
Every command requires `--library-type`, with no default:

- `--library-type` — `classical` or `popular`. Selects the tag/field schema in `config/library-schema.yml`.

`catalog` and `standardize` do something different for `--library-type popular`. See "Popular music library" below.

`cleanup` strips a smaller tag set for `popular`, but is otherwise the same operation in both modes. 

`remove-flac`, `convert`, and `structure` accept the flag but behave the same either way. 

`read` and `write` support only `--library-type classical` and exit with an error otherwise.

### Logging
Every command writes a timestamped log file to `logs/` in the repository root by default, in addition to the on-screen progress shown below for each command. The log file always keeps full detail (including per-file/per-track detail not shown on screen), regardless of `--log-level`. Two flags are available on every command:

- `--log-level` — Verbosity shown on screen (default: `INFO`). One of `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`.
- `--log-file` — Path to the log file (default: `logs/<command>_<timestamp>.log` in the repository root).

### Reading Tags
Read existing tags from a directory of FLAC files:

```bash
python src/tagger.py \
    read \
    --library-type classical \
    --dir "path/to/music/files" \
    --excel_out "tags.xlsx"
```

This will:
- Scan the directory recursively for FLAC files
- Extract tags and path information
- Save the results to the specified Excel file

Arguments:
- `--dir`, `-d`: Directory containing music files (required)
- `--excel_out`, `-o`: Output Excel file (required)

### Writing Tags
Update tags from an Excel file:

```bash
python src/tagger.py \
    write \
    --library-type classical \
    --excel_in "updated_tags.xlsx" \
    --excel_out "failed_tags.xlsx"
```

This will:
- Read tags from the input Excel file
- Repair any file that's missing an audio checksum (still all-zero) before writing its tags
- Update the FLAC files with new tags
- Rename each file to `NN - Title.flac`, with the track number zero-padded to the album's widest track number (so a 10-track album uses `01`, a 100-track disc uses `001`); the `TrackNumber` tag is padded to the same width
- Save any failed operations to the output Excel file

Arguments:
- `--excel_in`, `-i`: Input Excel file with tags (required)
- `--excel_out`, `-o`: Output Excel file for failed tags (required)

### Cleanup
Find and remove files that are not FLAC, CUE, LOG, or PDF. Also renames files with uppercase extensions to lowercase, strips any FLAC tag not allowed for the given `--library-type` (the allowed lists live in `config/library-schema.yml`; the popular list drops `COMPILATION` and ReplayGain tags), and checks every FLAC file for a missing padding block.

A FLAC file with no padding block forces mutagen to rewrite its entire audio stream the next time its tags are saved, since there's no reserved space to grow the metadata into (a freshly-ripped or freshly-encoded file often has none). `cleanup` re-saves any such file with no other change, which is enough for mutagen to add its own default padding block, so later tag writes to that file stay fast.

Tags removed are logged to `tags.csv` in `--dir`. Files missing a padding block are logged to `padding.csv` in `--dir`.

```bash
python src/tagger.py \
    cleanup \
    --library-type classical \
    --dir "path/to/music/files" \
    [--dry-run]
```

Arguments:
- `--library-type`: `classical` or `popular` (required)
- `--dir`, `-d`: Directory to scan for files (required)
- `--dry-run`: Generate a report without making changes

### Remove FLAC
Delete FLAC, log, cue, accurip, playlist (`.m3u`/`.m3u8`), and image (`.jpg`/`.png`/`.tif`/`.bmp`) files recursively under a directory, matched case-insensitively. Run this after converting an album's FLAC files to MP3 by some other tool, to leave behind only the MP3s and anything else not in that list.

```bash
python src/tagger.py \
    remove-flac \
    --library-type classical \
    --dir "path/to/music/files"
```

Arguments:
- `--library-type`: `classical` or `popular` (required; no effect on this command)
- `--dir`, `-d`: Directory to scan for files (required)

### Convert
Convert FLAC files that are not already 16-bit 44 kHz to 16-bit 44 kHz using SoX. Supports an overwrite option and dry-run reports.

```bash
python src/tagger.py \
    convert \
    --library-type classical \
    --dir "path/to/music/files" \
    [--dry-run] [--overwrite]
```

Or convert from a previously generated file list:

```bash
python src/tagger.py \
    convert \
    --library-type classical \
    --file-list "convert.csv" \
    [--overwrite]
```

Arguments:
- `--library-type`: `classical` or `popular` (required; no effect on this command)
- `--dir`, `-d`: Directory to scan for FLAC files
- `--file-list`: CSV of files to convert (must specify `--dir` or `--file-list`)
- `--dry-run`: Generate a report of files to convert without converting
- `--overwrite`: Overwrite the original files after conversion

### Structure
Organize and clean up album directories. Supports creating `Scans.pdf`, renaming disc folders, and removing unnecessary files and empty directories. Generates a CSV summarizing all actions.

```bash
python src/tagger.py \
    structure \
    --library-type classical \
    --dir "path/to/music/files" \
    --mode [make_scans|fix_scans|rename_dirs|cleanup|all] \
    [--dry-run] [--output-csv "output.csv"]
```

Arguments:
- `--library-type`: `classical` or `popular` (required; no effect on this command)
- `--dir`, `-d`: Directory to process (required)
- `--mode`: Mode of operation (required). Options:
  - `make_scans`: Creates `Scans.pdf` for each subdirectory and deletes original image and PDF files.
  - `fix_scans`: Detects and repairs existing `Scans.pdf` files whose pages are absurdly oversized due to bogus image DPI metadata.
  - `rename_dirs`: Renames disc folders based on audio file content and naming patterns.
  - `cleanup`: Removes unnecessary files and empty directories.
  - `all`: Combines all modes into a single operation (run in the order `make_scans` -> `fix_scans` -> `rename_dirs` -> `cleanup`).
- `--dry-run`: Logs actions without making changes.
- `--output-csv`: Path to the output CSV file summarizing all actions (default: `output.csv` in `--dir`).

#### Structure modes
1. **`make_scans`**:
   - Combines image and PDF files in each subdirectory into a single `Scans.pdf`.
   - Deletes the original files after creating the PDF.
   - Logs included files to the CSV file.
   - Image DPI metadata is clamped to a sane range (36-1200) before computing page dimensions, so a bogus value like `dpi=1` no longer produces a 700-inch-wide page.

2. **`fix_scans`**:
   - Scans every `Scans.pdf` under `--dir` and flags any page wider or taller than 200 inches (14400 pt).
   - Rebuilds each offending page from its embedded image at its natural pixel size (72 dpi). Pages that are not oversized, or that don't contain a single embedded image (e.g. merged-in booklet PDFs), are passed through unchanged.
   - The fixed file is written next to the original and atomically swapped in.
   - With `--dry-run`, only reports offending pages with current dimensions; no files are modified.

3. **`rename_dirs`**:
   - Renames disc folders to a standardized format (`Disc #`) based on audio file content.
   - Generates a CSV file with mappings of original folder names to revised names.

4. **`cleanup`**:
   - Removes files that do not match allowed extensions (`.pdf`, `.log`, `.cue`, `.flac`, `.ape`, `.wv`, `.wav`).
   - Removes empty directories.
   - Logs deleted files and directories to the CSV file.
   - Note: this is distinct from the top-level `cleanup` command.

5. **`all`**:
   - Combines `make_scans`, `fix_scans`, `rename_dirs`, and `cleanup` into a single operation, in that order, so any newly-created `Scans.pdf` is also checked/repaired before the later modes run.
   - Logs all actions to the CSV file, separated by mode.

#### CSV Output
The CSV file summarizes all actions performed, or that would be performed in `--dry-run` mode. Each mode is separated by a blank line and includes appropriate headers.

### Standardize
Rename album and disc folders to standard form, rename each album's CUE/LOG files to match its `Album` tag, and normalize the `DiscNumber` tag. Also supports bulk retagging of specific field values.

`--library-type classical` (folder renaming, CUE/LOG renaming, bulk retagging below) has a live `--dir`-only mode that changes files on disk directly. `--library-type popular` mostly doesn't: most popular changes go through `--dry-run` to write a report, then `--file-list` to apply it, so they're reviewed before anything moves -- except a naming-only album rename and trimming leading/trailing whitespace from `ARTIST` / `ALBUMARTIST` / `ALBUM` tags, which a bare `--dir` popular live run applies immediately, the same as classical; see "Popular library standardize" below.

#### Folder renaming

Scan and rename folders in one step: 

```bash
python src/tagger.py \
    standardize \
    --library-type classical \
    --dir "path/to/music/files"
```

Standard form for an album folder is:

```text
[YYYY] Album (performance information)
```

Performance info follows these templates:

| Tags present | Parenthetical |
|---|---|
| Orchestra | `(Orchestra)` |
| Orchestra + Conductor | `(Orchestra with Conductor)` |
| Orchestra + Soloist | `(Orchestra with Soloist)` |
| Soloist | `(Soloist)` |
| Orchestra + Conductor + Soloist | `(Orchestra with Conductor and Soloist)` |
| Conductor + Soloist | `(Conductor with Soloist)` |

Other combinations are flagged and not renamed.

Dry-run mode writes one row per planned disc rename, planned album rename, planned CUE/LOG file rename, or flagged item:

```bash
python src/tagger.py \
    standardize \
    --library-type classical \
    --dir "path/to/music/files" \
    --dry-run \
    --output-file "renames.csv"
```

Columns:

- `path`: parent directory of the folder to rename, or the directory holding the CUE/LOG file
- `original_name` / `new_name`: folder name, or CUE/LOG file name
- `type` (`disc` \| `album` \| `file`), `status` (`planned` \| `flagged` \| `skipped`), `flag_reason`
- observed tag summaries and chosen year/album/orchestra/conductor/soloist
- `performance_info`

Before applying, manually review each row whose `status` is empty, `planned`, or `flagged`. Edit `new_name` when needed. For empty or `flagged` rows you want to apply, set `status` to `planned` (and fill in a `new_name` if it was blank). Rows that are not `planned` are skipped.

Apply the reviewed CSV:

```bash
python src/tagger.py \
    standardize \
    --library-type classical \
    --file-list "renames.csv"
```

Arguments:
- `--library-type`: only `classical` is supported (required)
- `--dir`, `-d`: Directory to scan (required for dry-run, one-pass rename, and retag; optional for rename `--file-list`)
- `--file-list`: Rename plan CSV or retag map CSV (detected by columns)
- `--dry-run`: Write planned/flagged renames without making changes (`--output-file` required)
- `--output-file`: CSV report (required with `--dry-run`)

#### CUE and LOG files

`standardize` also renames each album's `.cue` and `.log` files to match its `Album` tag:

- Single-disc album: `<Album>.cue` and `<Album>.log` in the album folder.
- Multi-disc album: `<Album> - Disc N.cue` and `<Album> - Disc N.log` inside each `Disc N` folder, where `Disc N` is that disc folder's canonical name (disc number zero-padded to the same width as the `Disc NN` folders).

`<Album>` is the `Album` tag with `/` and `:` replaced, so it matches the album portion of the folder name. These renames appear as `type` `file` rows in the dry-run CSV and are applied from the reviewed `--file-list`, the same as folder renames. A folder holding more than one `.cue` (or more than one `.log`) is flagged and left untouched, as is any album whose `Album` tag cannot be resolved (missing or conflicting across tracks).

A live `--dir` run also normalizes the `DiscNumber` tag on every FLAC: on a multi-disc album it is set to the padded disc-folder number; on a single-disc album it is removed. It also pads the `TrackNumber` tag to the album's widest track number (counting every disc, so all discs share one width) and renames each `NN - Title.flac` file to match. Like the Soloists normalization, these happen automatically on live runs and are not previewed row by row in the dry-run CSV.

#### Bulk-retagging

Dry-run mode also writes unique tag lists next to `--output-file`: `{stem}_albums.csv`, `{stem}_orchestras.csv`, `{stem}_conductors.csv`, and `{stem}_soloists.csv`. 

Review those lists to standardize tag spellings before applying renames.

Then apply a reviewed retag map: 

```bash
python src/tagger.py \
    standardize \
    --library-type classical \
    --dir "path/to/music/files" \
    --file-list "classical_conductors_reviewed.csv"
```

Only rows with non-empty `new_*` that differ from `original_*` are applied. Album / Orchestra / Conductor use whole-field exact match; Soloists remap matching `;`-separated tokens and rejoin with `; `. If the reviewed CSV includes soloist rows, the remapped Soloists tag is also normalized on every matching file: each person is stored as `Last, First`, exact duplicates are dropped, and the list is sorted alphabetically by last name.

After retagging, any album with at least one changed file is rescanned and standardized to match the current tags: its CUE/LOG files are renamed, its `DiscNumber` and `TrackNumber` tags normalized (and track files renamed to match), and its disc/album folders renamed, following the same conventions as a plain `--dir` run above. Albums the retag map didn't touch are left alone.

#### Popular library standardize

The popular library's folder layout is `Super-Genre/Genre/Artist/[Grouping]/Album`. `--dry-run` writes one combined report covering several things at once:

- where an album's `GENRE` tag disagrees with its `Super-Genre/Genre` location, using the allowed Super-Genres and Genres in `config/library-schema.yml` (taken from `super-genres.md`)
- a Super-Genre or Genre folder that doesn't belong there at all
- a Grouping folder (the optional folder between Artist and the album, e.g. `Studio`, `Live`, `Compilation`, `Box Set`) whose name isn't in the `groupings` list in `config/library-schema.yml`
- an album whose `ARTIST` / `ALBUMARTIST` tags don't match its Artist folder: it should be either a single-artist album (every track `ARTIST` = the folder name, no `ALBUMARTIST`) or a compilation (every track carries `ALBUMARTIST` = the folder name), and it is neither.
- an Artist folder whose albums don't all resolve to the same artist
- an album folder whose name isn't the derived `[earliest DATE] ALBUM`: a name that isn't `[YYYY] Title` at all, a `[YYYYa]` year-letter suffix, a compound folder that chains two dated releases, tracks that disagree on `ALBUM` or `DATE`, a `DATE` tag that isn't a plain four-digit year (a full date, "c. 1975", or digits run together all count as defective and block deriving the name until fixed), a folder year that isn't the earliest `DATE` tag, or a title that doesn't match the `ALBUM` tag
- a `DATE` + `ALBUM` combination that more than one album folder uses for the same artist (`ALBUMARTIST` where the album has one, otherwise `ARTIST`)

`ARTIST` / `ALBUMARTIST` / `ALBUM` values and Artist/Album folder names must have no leading or trailing whitespace. A stray space at the start or end of a value (or a folder name) is its own reported defect, and on an `ALBUM` tag it also blocks deriving `new_album` until fixed, since the tag text goes into the folder name verbatim.

Every change goes through this report, then `--file-list` to apply it, so the classification is always reviewed first -- with two exceptions, both applied immediately by a bare `--dir` live run (`standardize --library-type popular --dir "path/to/popular/library"`, no `--dry-run`, no `--file-list`), the same way classical's live mode works: it renames/rewrites on disk and logs progress, and does not write a CSV.

- A naming-only album rename: the folder just needs to become the derived `[earliest DATE] ALBUM`, nothing else wrong -- never edits a tag, so it doesn't need review.
- Leading/trailing whitespace cleanup: a stray leading or trailing space is trimmed from `ARTIST`, `ALBUMARTIST`, and `ALBUM` tags whenever doing so alone would make that check fully pass -- an `ARTIST`/`ALBUMARTIST` trim is skipped if a genuine identity ambiguity would remain even once clean (that still needs `--file-list`), but `ALBUM` is trimmed regardless of any other, unrelated problem the album has. An Artist folder whose only problem is leading/trailing whitespace on its own name is renamed the same way. Trimming an `ALBUM` tag that makes a naming-only rename newly derivable is picked up by the rename step above in the same run.

An album that also needs a Genre move, or that has any other problem, is left untouched and still shows up in the next `--dry-run`. A rename whose destination is contested -- another album folder derives the identical name (a real `DATE` + `ALBUM` collision for that artist, the same thing an `album-collision` row flags), or a folder already sits there -- is also left untouched rather than applied and erroring partway through; a warning names the source folders involved so the collision can be resolved by hand.

`--dir` can point at the library root, or at any Super-Genre or Genre folder inside it, to check just that subtree -- the true library root is found automatically by walking up from `--dir` to the outermost ancestor folder named like one of the ten Super-Genres (some Super-Genres, e.g. `Rock`, also have a catch-all Genre of the same name inside them, so the walk can't stop at the first match), so every path in the report is relative to the real root, not to wherever `--dir` happened to point.

```bash
python src/tagger.py \
    standardize \
    --library-type popular \
    --dir "path/to/popular/library" \
    --dry-run \
    --output-file "report.csv"
```

Live mode (naming-only renames plus leading/trailing whitespace cleanup, applied immediately, no CSV):

```bash
python src/tagger.py \
    standardize \
    --library-type popular \
    --dir "path/to/popular/library"
```

On a large library, walking every album folder and reading every FLAC's tags is most of the cost of both `--dry-run` and the live run -- and once most of the library is already clean, that full walk is spent almost entirely re-confirming albums that don't need anything. `--scope-file` skips it: give it a previous report (or any CSV with a `path` column), and only the album folders found under its unique paths are checked, live-cleaned, or renamed, instead of walking `--dir` from scratch. Works with `--dry-run` or a bare `--dir` live run; not with `--file-list` (which already has its own explicit row list). The trade-off: a Grouping/Artist-folder/`DATE`+`ALBUM`-collision problem can only be reported if it happens to involve an album inside this run's scope, so run an occasional unscoped `--dry-run` to catch anything new elsewhere in the library.

```bash
python src/tagger.py \
    standardize \
    --library-type popular \
    --dir "path/to/popular/library" \
    --dry-run \
    --output-file "report.csv" \
    --scope-file "report.csv"
```

Every row shares one column set:

- `type` (`album` \| `genre-folder` \| `grouping-folder` \| `artist-folder` \| `album-collision`), `path`
- `super_genre`, `genre_folder` (the current Genre folder, blank if there is none), `genre_tag` (album rows only), `album_tag` (album rows: the distinct `ALBUM` tag values; `album-collision` rows: the shared derived `[YYYY] Title`), `date_tag` (album rows: the distinct `DATE` tag values), `artist`, `album_artist` (the distinct `ARTIST`/`ALBUMARTIST` values the album's tracks carry; on an `artist-folder` row, the folder name), `grouping`
- `status` (`planned` \| `flagged`), `flag_reason` (populated only when `status` is `flagged`; every reason that applied, `; `-joined). Albums already filed correctly are counted in the run summary but left out of the report, so the file holds only rows that need a decision.
- `new_super_genre`, `new_genre_folder`, `new_grouping`, `new_artist`, `new_albumartist`, `new_album` (the derived `[earliest DATE] ALBUM` folder name; used as the rename target when a naming-only fix is `planned`), `new_path`

A `flagged` album needs attention: a missing `GENRE` tag, tracks that disagree with each other, a `GENRE` value that isn't an allowed genre, an album with no artist folder above it, or `ARTIST` / `ALBUMARTIST` tags that don't match the Artist folder. For the artist case the `flag_reason` says which column to fill: `new_artist` = folder name for a single-artist album (rewrites `ARTIST` on every track, drops every `ALBUMARTIST`), or `new_albumartist` = folder name for a compilation (sets `ALBUMARTIST` on every track, leaves `ARTIST`). Fill one and set `status` to `planned`. An album with an artist problem is `flagged` even when its genre could otherwise be moved automatically; apply the artist fix, re-run, and the genre move then appears as `planned`. A `genre-folder` row flags a folder itself, independent of any album inside it: an unrecognized top-level folder, or a Super-Genre's child folder that isn't one of its allowed genres. There's no automatic fix for a `genre-folder` row -- it disappears on its own once every album under it has moved out.

A `planned` album has one shared, allowed `GENRE` tag and no artist or ALBUM-naming problem beyond a folder name that just needs to match the derived `new_album`, but something about it still needs to move: wrong Super-Genre, wrong Genre folder within the right Super-Genre, a leftover nested Genre folder, a folder name that doesn't yet equal `new_album` (a year-letter suffix, a folder year that isn't the earliest `DATE`, or a title that doesn't match `ALBUM`), or both a genre move and a rename at once. `new_super_genre` / `new_genre_folder` / `new_path` are filled in automatically and are ready to apply as-is; a naming-only fix touches no tag, only the folder name. A pure naming-only row (no Genre move mixed in) doesn't need this round trip at all -- a bare `--dir` live run applies it immediately (see above); it only shows up here if you ran `--dry-run` before the live run got to it.

A `flagged` `grouping-folder` row is a Grouping folder whose name isn't allowed (multiple albums under the same offending folder collapse into one row). Unlike a genre move, there's no automatic target: fill in `new_grouping` with an allowed name and change `status` to `planned` for the ones to fix this round; `new_path` can be left blank (it's derived from `new_grouping`) or filled in by hand.

A `flagged` `artist-folder` row is an Artist folder whose albums don't all resolve to the folder's own name; the `flag_reason` lists the album folders that cause it. Fix those album rows -- `--file-list` never applies an `artist-folder` row, and it clears on its own once the album rows under it are fixed and the report is re-run. (The same Artist folder name may sit at more than one path in the tree; that is allowed and not flagged.)

`new_album` is the derived `[earliest DATE] ALBUM` (an ASCII colon in the `ALBUM` tag becomes ` -` in the folder name, matching the classical convention; a folder that still uses the full-width colon `：` or `;` fails the match and is flagged). When the *only* thing wrong with an album's naming is that its folder doesn't yet match `new_album` -- a year-letter suffix, a folder year that isn't the earliest `DATE`, whitespace on the folder's own name, or a plain title mismatch -- that's safe to fix automatically, since it never touches a tag: the row comes back `planned` with `new_path` ending in `new_album`, ready to apply via `--file-list` like a genre move (if the Genre also needs to move, both land in the same `new_path`, one `os.rename` at apply time). Everything else about ALBUM naming stays flag-only, because there's no derived name to rename to: a folder name that isn't `[YYYY] Title` at all, a compound folder chaining two dated releases, a missing/mixed/whitespace-padded `ALBUM` tag, or a `DATE` tag that isn't a plain four-digit year. Fix the tags or split the folder by hand, then re-run `--dry-run`.

A `flagged` `album-collision` row is a `DATE` + `ALBUM` combination that more than one album folder resolves to for the same artist (keyed on `ALBUMARTIST` where the album has one, otherwise `ARTIST`); the `flag_reason` lists the colliding folders. `--file-list` never applies it; resolve the duplicate by hand. The complete uniqueness check needs a full-library `--dry-run` -- a scoped `--dir` run only compares albums inside that subtree.

Apply the reviewed report:

```bash
python src/tagger.py \
    standardize \
    --library-type popular \
    --dir "path/to/popular/library" \
    --file-list "report.csv"
```

`planned` rows apply in this order: artist retags first (`new_artist` / `new_albumartist` rows rewrite `ARTIST` / `ALBUMARTIST` on every FLAC in the album in place, including `Disc N` folders; no folder is moved and the audio checksum is unchanged), then album moves/renames -- a genre move, a naming-only rename to `new_album`, or both combined into one destination (creating destination folders as needed; an existing destination is refused, not overwritten) -- then `grouping-folder` renames -- or, if the chosen `new_grouping` name already exists as a sibling, a merge into it (a colliding album name inside the merge is left in place and reported, not lost). After a move or rename, any folder left empty behind it is removed, up to but never past a Super-Genre folder (a folder holding only `.DS_Store` counts as empty). A single album row can't be both a move/rename and an artist retag; if it needs both, apply the artist fix, re-run `--dry-run`, then apply the move/rename.

If an album both needs a genre move and sits under a Grouping folder that also needs fixing, apply the genre fix first, then re-run `--dry-run` to get a fresh report before filling in and applying the Grouping fix -- a Grouping row's `path` can go stale if its Artist folder moved as part of a genre fix in the same batch (this fails safely with a "missing source" error rather than moving anything to the wrong place).

### Catalog
Build or update a persistent inventory of every FLAC track in a directory, with its canonical tags. Unlike `read`, which extracts *legacy* tags for migration into the canonical schema, `catalog` reads the canonical tags already present on already-tagged files, and is meant to be rerun periodically as the library changes.

```bash
python src/tagger.py \
    catalog \
    --library-type classical \
    --dir "path/to/music/library" \
    --db "catalog.db" \
    [--prune]
```

This will:
- Scan the directory recursively for FLAC files
- Read the fields for this `--library-type` (see `config/library-schema.yml`) directly from each file
- Repair any file that's missing an audio checksum (still all-zero), and catalog it under its real checksum
- Add or update one row per track in the SQLite database and the XLSX export

Use a separate `--db` file for each library. A catalog database records which `--library-type` built it and refuses a later run with a different one.

Arguments:
- `--library-type`: `classical` or `popular` (required)
- `--dir`, `-d`: Directory containing music files (required)
- `--db`: filename for the SQLite catalog database and XLSX export (required)
- `--prune`: Remove rows for tracks no longer found in `--dir`

#### Track identity
Each track is keyed on `audio_md5`, a checksum of the decoded audio samples that FLAC's encoder embeds in every file. Unlike a file path, this key survives everything else in this tool that renames files or folders (`write`, `structure --mode rename_dirs`, `standardize`) — a track keeps the same catalog row across any of those operations, with its `path` column simply updated to match. The key only changes if the audio itself changes, for example after `convert`.

Because the key is derived from the audio itself, two different files can end up sharing one catalog row, for two different reasons:

- **Missing checksums.** A small number of FLAC encoders never compute this checksum, leaving it as all zeros. `catalog` repairs these automatically: it decodes the file with `sox`, computes the real checksum, and writes it back into the file's own STREAMINFO block, so the repair is permanent and the file gets its own catalog row from then on. If a repair attempt fails (for example, `sox` isn't installed, or the file can't be decoded), the file falls back to the old behavior: it's still catalogued, but under the shared all-zero key, so it may share a row with other unrepaired files. Every file `catalog` finds missing a checksum, whether repaired or not, is listed in `missing_checksums.csv`, written next to the XLSX catalog export. Each row has the file's path, whether it was repaired, the new checksum if it was, and the reason if it wasn't.
- **Genuinely identical audio.** Two different files can have real, correctly-computed checksums that just happen to match — the same recording appearing on more than one release, for example. `catalog` can't repair this (there's nothing wrong with either file), so it reports it instead: every file involved in such a match is listed in `duplicates.csv`, written next to the XLSX catalog export, with the file that ends up kept in the catalog marked `kept` and the rest marked `shadowed`. Deciding what to do about a genuine duplicate (keep both, remove one, merge tags) is left to you.

#### Staying in sync
Because files can be deleted or moved outside this tool, `catalog` can't be told about a deletion directly — it notices one the next time it scans and a previously-catalogued track isn't there. Every track found in a scan gets its `last_seen` timestamp updated; run without `--prune`, a track missing from the current scan just stops getting a fresh `last_seen` (it stays in the catalog, visibly stale). Run with `--prune`, any row not touched by the current scan is deleted.

#### Output files
The SQLite database always has one `tracks` table, with `audio_md5` as the primary key, a `path` column, a `last_seen` timestamp, and one column per catalog field for this `--library-type`, named in snake_case (`year_recorded`, `catalog_number`, and so on). A small `meta` table records the `--library-type` the database was built for.

The XLSX export always has a `Tracks` tab mirroring the full table (with the display tag names as headers), plus one summary tab per entry in the schema's `unique_tabs`:
- Classical: `Tracks`, plus `Unique Works` (one row per unique combination of the fields that identify a musical work: `Composer`, `Genre`, `Arranger`, `Work`, `Work Number`, `InitialKey`, `Catalog #`, `Opus`, `Opus Number`, `Epithet`, `Movement`).
- Popular: `Tracks`, plus five single-column lists of distinct tag values to work through when tagging new imports: `Unique Genres`, `Unique Artists`, `Unique Dates`, `Unique Albums`, `Unique Titles`.
  - `Unique Artists` pools two tags into one column: every distinct name from `ARTIST` (a multi-valued `ARTIST` is split so each name counts on its own) or `ALBUMARTIST`, deduplicated and sorted, so every artist name can be checked for consistent spelling across both tags.
  - The other four are the distinct values of `GENRE`, `DATE`, `ALBUM`, and `TITLE`.
  - A track whose tag is missing or empty shows as `(none)` at the top of the list (for `Unique Artists`, only a track with neither `ARTIST` nor `ALBUMARTIST`), so an untagged file stays visible instead of becoming a blank row.

Folder-vs-tag review for the popular library (genre folders, Grouping folders, Artist folders, album folder names) is done by `standardize --library-type popular`, not by `catalog`; see "Popular library standardize" above.

If any checksums were missing, `catalog` also writes `missing_checksums.csv` in the same directory as `--db`; if any genuine audio duplicates were found, it writes `duplicates.csv` there too (see "Track identity" above for both).

### Popular music library

`--library-type popular` selects the popular schema in `config/library-schema.yml` instead of the classical Tag Fields above. The popular tag set is:

- Required on every track: `ARTIST`, `ALBUM`, `TITLE`, `DATE`, `GENRE`, `TRACKNUMBER`.
- `DISCNUMBER` on multi-disc sets; `ALBUMARTIST` when the track artist differs from the album's artist.
- Nothing else is allowed, including `COMPILATION` and ReplayGain tags.

What each command does with `--library-type popular` today:

- `cleanup` — strips any tag not in the popular list above (file keep-list is unchanged).
- `catalog` — a full inventory, same shape as the classical catalog: a popular-schema SQLite database and an XLSX with a per-track `Tracks` tab plus the `Unique Genres`, `Unique Artists`, `Unique Dates`, `Unique Albums`, and `Unique Titles` lists. Keep it in a different `--db` file from the classical catalog.
- `standardize` — checks and fixes where an album's `GENRE` tag disagrees with the `Super-Genre/Genre` folder layout, where a Grouping folder isn't on the allowed list, where an album's `ARTIST` / `ALBUMARTIST` tags don't match its Artist folder, and where an album folder's name doesn't yet match the derived `[earliest DATE] ALBUM` (album-level tag fixes and naming-only renames both apply via `--file-list`; per-track edits and folder merges stay manual). It also flags, without fixing, a folder name that isn't `[YYYY] Title` at all, a compound folder, tracks that disagree on `ALBUM` / `DATE`, and `DATE` + `ALBUM` combinations that aren't unique for an artist. See "Popular library standardize" above. `--dry-run` writes a report and `--file-list` applies it for everything that needs review; a bare `--dir` with neither flag applies the two cases that don't need review (a naming-only album rename, and trimming leading/trailing whitespace from `ARTIST` / `ALBUMARTIST` / `ALBUM` tags and Artist folder names).
- `remove-flac`, `convert`, `structure` — accept the flag but behave the same as for `classical`.
- `read`, `write` — not supported; they exit with an error.

Applying the album-folder renames and `ALBUM` retags from the report, `ARTIST` folder-name normalization (`Last, First` / `Name, The` folder renames and enforcing the `Last, First`, sorted, `;`-delimited form on the tag), per-track `ARTIST` edits, and the `feat.`/`with` clean-up are not implemented yet.

### Error Handling
- Failed tag operations are logged to a separate Excel file
- The utility preserves the original tags if an update operation fails
- Unicode characters are properly handled using the XLSXWriter engine

## Utility Scripts
These standalone scripts remain under `utils/` and are not yet integrated into `tagger.py`.

### Find and Remove Empty Tags Script
The `find_remove_empty_tags.py` script finds and removes empty tags from FLAC files.

#### Usage
```bash
python utils/find_remove_empty_tags.py "path/to/music/files" [--dry-run]
```

- `dir`: Directory to search for FLAC files.
- `--dry-run`: Generate a report without removing empty tags.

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
