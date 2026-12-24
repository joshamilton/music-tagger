################################################################################
### test_tagger.py
### Copyright (c) 2024, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################
import logging
import pytest
import os
from argparse import ArgumentParser, Namespace
from src.tagger import add_library_format_argument, main, validate_inputs, validate_library_format

################################################################################
### Tests
################################################################################

@pytest.fixture(autouse=True)
def reset_root_logger():
    """Restore the root logger's handlers/level after each test, since
    main() configures logging as a side effect (like logging.basicConfig,
    it mutates global state)."""
    original_handlers = logging.root.handlers[:]
    original_level = logging.root.level
    yield
    logging.root.handlers = original_handlers
    logging.root.level = original_level

def test_main_writes_log_file_at_explicit_log_file_path(tmp_path, monkeypatch):
    """An end-to-end check that main() centralizes logging correctly: a
    subcommand run with --log-file produces a non-empty log file at that
    exact path (not the real repo's logs/ directory), containing the same
    text the command prints to the console."""
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    log_file = tmp_path / "custom.log"

    monkeypatch.setattr(
        'sys.argv',
        ['tagger.py', 'cleanup', '--library-type', 'classical',
         '--dir', str(music_dir), '--log-file', str(log_file)],
    )

    main()

    assert log_file.is_file()
    content = log_file.read_text()
    assert "Scanning directory for files to process..." in content
    assert "Fixed 0 disallowed tag(s) and 0 missing padding block(s) across 0 file(s)." in content

@pytest.fixture
# Create a temporary directory, input Excel file, and output Excel file path
# Used to test the validate_inputs function
def setup_directories_and_files(tmp_path):
    # Create a temporary directory
    valid_dir = tmp_path / "valid_dir"
    valid_dir.mkdir()

    # Create a temporary input Excel file
    input_excel = tmp_path / "input.xlsx"
    input_excel.touch()

    # Create a temporary output directory
    output_dir = tmp_path / "output_dir"
    output_dir.mkdir()

    # Create a temporary output Excel file path
    output_excel = output_dir / "output.xlsx"

    return valid_dir, input_excel, output_excel

# Test cases for validate_inputs
def test_validate_inputs_read_mode_valid(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='read', dir=str(valid_dir), excel_out=str(output_excel))
    validate_inputs(args)

def test_validate_inputs_read_mode_invalid_dir(setup_directories_and_files):
    _, _, output_excel = setup_directories_and_files
    args = Namespace(command='read', dir='invalid_dir', excel_out=str(output_excel))
    with pytest.raises(ValueError, match="Invalid or missing directory path containing music files."):
        validate_inputs(args)

def test_validate_inputs_read_mode_missing_dir(setup_directories_and_files):
    _, _, output_excel = setup_directories_and_files
    args = Namespace(command='read', dir=None, excel_out=str(output_excel))
    with pytest.raises(ValueError, match="Invalid or missing directory path containing music files."):
        validate_inputs(args)

def test_validate_inputs_read_mode_invalid_output(setup_directories_and_files):
    valid_dir, _, _ = setup_directories_and_files
    args = Namespace(command='read', dir=str(valid_dir), excel_out='invalid_path/output.xlsx')
    with pytest.raises(ValueError, match="Invalid or missing file path for writing tag information."):
        validate_inputs(args)

def test_validate_inputs_read_mode_missing_output(setup_directories_and_files):
    valid_dir, _, _ = setup_directories_and_files
    args = Namespace(command='read', dir=str(valid_dir), excel_out=None)
    with pytest.raises(ValueError, match="Invalid or missing file path for writing tag information."):
        validate_inputs(args)

def test_validate_inputs_write_mode_valid(setup_directories_and_files):
    _, input_excel, output_excel = setup_directories_and_files
    args = Namespace(command='write', excel_in=str(input_excel), excel_out=str(output_excel))
    validate_inputs(args)

def test_validate_inputs_write_mode_invalid_input(setup_directories_and_files):
    _, _, output_excel = setup_directories_and_files
    args = Namespace(command='write', excel_in='invalid_input.xlsx', excel_out=str(output_excel))
    with pytest.raises(ValueError, match="Invalid or missing file path for reading tag information."):
        validate_inputs(args)

def test_validate_inputs_write_mode_missing_input(setup_directories_and_files):
    _, _, output_excel = setup_directories_and_files
    args = Namespace(command='write', excel_in=None, excel_out=str(output_excel))
    with pytest.raises(ValueError, match="Invalid or missing file path for reading tag information."):
        validate_inputs(args)

def test_validate_inputs_write_mode_invalid_output(setup_directories_and_files):
    _, input_excel, _ = setup_directories_and_files
    args = Namespace(command='write', excel_in=str(input_excel), excel_out='invalid_path/output.xlsx')
    with pytest.raises(ValueError, match="Invalid or missing file path for writing failed tags."):
        validate_inputs(args)

def test_validate_inputs_write_mode_missing_output(setup_directories_and_files):
    _, input_excel, _ = setup_directories_and_files
    args = Namespace(command='write', excel_in=str(input_excel), excel_out=None)
    with pytest.raises(ValueError, match="Invalid or missing file path for writing failed tags."):
        validate_inputs(args)

def test_validate_inputs_catalog_mode_valid(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    output_dir = output_excel.parent
    args = Namespace(command='catalog', dir=str(valid_dir),
                      db=str(output_dir / "catalog.db"),
                      prune=False)
    validate_inputs(args)

def test_validate_inputs_catalog_mode_invalid_dir(setup_directories_and_files):
    _, _, output_excel = setup_directories_and_files
    output_dir = output_excel.parent
    args = Namespace(command='catalog', dir='invalid_dir',
                      db=str(output_dir / "catalog.db"),
                      prune=False)
    with pytest.raises(ValueError, match="Invalid or missing directory path containing music files."):
        validate_inputs(args)

def test_validate_inputs_catalog_mode_missing_dir(setup_directories_and_files):
    _, _, output_excel = setup_directories_and_files
    output_dir = output_excel.parent
    args = Namespace(command='catalog', dir=None,
                      db=str(output_dir / "catalog.db"),
                      prune=False)
    with pytest.raises(ValueError, match="Invalid or missing directory path containing music files."):
        validate_inputs(args)

def test_validate_inputs_catalog_mode_invalid_db(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    output_dir = output_excel.parent
    args = Namespace(command='catalog', dir=str(valid_dir),
                      db='invalid_path/catalog.db',
                      prune=False)
    with pytest.raises(ValueError, match="Invalid or missing path for the catalog database."):
        validate_inputs(args)

################################################################################
### --library-type
################################################################################

@pytest.mark.parametrize('command', ['read', 'write'])
def test_validate_inputs_rejects_popular_for_classical_only_commands(command, setup_directories_and_files):
    valid_dir, input_excel, output_excel = setup_directories_and_files
    args = Namespace(command=command, library_type='popular',
                     dir=str(valid_dir), excel_in=str(input_excel), excel_out=str(output_excel),
                     file_list=None, dry_run=False, output_dir=None)
    with pytest.raises(ValueError, match=f"The '{command}' command supports only --library-type classical."):
        validate_inputs(args)

@pytest.mark.parametrize('command', ['read', 'write', 'standardize'])
def test_validate_inputs_allows_classical_for_classical_only_commands(command, setup_directories_and_files):
    valid_dir, input_excel, output_excel = setup_directories_and_files
    args = Namespace(command=command, library_type='classical',
                     dir=str(valid_dir), excel_in=str(input_excel), excel_out=str(output_excel))
    validate_inputs(args)

def test_validate_inputs_allows_popular_for_catalog(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='catalog', library_type='popular', dir=str(valid_dir),
                     db=str(output_excel.parent / "catalog.db"), prune=False)
    validate_inputs(args)

def test_validate_inputs_does_not_check_standardize_args(setup_directories_and_files):
    # standardize.py's own run() validates --mode-specific requirements
    # (see tests/test_standardize.py); validate_inputs no-ops for it.
    args = Namespace(command='standardize', library_type='popular')
    validate_inputs(args)

################################################################################
### --library-format
################################################################################

@pytest.mark.parametrize('value', ['lossless', 'lossy'])
def test_validate_library_format_popular_accepts_either(value):
    args = Namespace(library_type='popular', library_format=value)
    validate_library_format(args)
    assert args.library_format == value

def test_validate_library_format_popular_requires_the_flag():
    args = Namespace(library_type='popular', library_format=None)
    with pytest.raises(ValueError, match="--library-format is required with --library-type popular"):
        validate_library_format(args)

def test_validate_library_format_classical_defaults_to_lossless():
    args = Namespace(library_type='classical', library_format=None)
    validate_library_format(args)
    assert args.library_format == 'lossless'

def test_validate_library_format_classical_accepts_lossless():
    args = Namespace(library_type='classical', library_format='lossless')
    validate_library_format(args)
    assert args.library_format == 'lossless'

def test_validate_library_format_classical_rejects_lossy():
    args = Namespace(library_type='classical', library_format='lossy')
    with pytest.raises(ValueError, match="--library-type classical supports only --library-format lossless"):
        validate_library_format(args)

def test_validate_inputs_checks_library_format_when_the_command_has_it(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='catalog', library_type='popular', library_format=None, dir=str(valid_dir),
                     db=str(output_excel.parent / "catalog.db"), prune=False)
    with pytest.raises(ValueError, match="--library-format is required"):
        validate_inputs(args)

def test_validate_inputs_skips_library_format_when_the_command_lacks_it(setup_directories_and_files):
    # A command without the flag has no library_format attribute; it is
    # neither required nor added.
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='catalog', library_type='popular', dir=str(valid_dir),
                     db=str(output_excel.parent / "catalog.db"), prune=False)
    validate_inputs(args)
    assert not hasattr(args, 'library_format')

def test_add_library_format_argument_parses_both_values_and_defaults_to_none():
    parser = ArgumentParser()
    add_library_format_argument(parser)
    assert parser.parse_args([]).library_format is None
    assert parser.parse_args(['--library-format', 'lossy']).library_format == 'lossy'
    assert parser.parse_args(['--library-format', 'lossless']).library_format == 'lossless'
    with pytest.raises(SystemExit):
        parser.parse_args(['--library-format', 'mp3'])

def test_validate_inputs_cleanup_rejects_missing_output_dir(setup_directories_and_files):
    valid_dir, _, _ = setup_directories_and_files
    args = Namespace(command='cleanup', library_type='popular', library_format='lossy',
                     dir=str(valid_dir), output_dir=str(valid_dir / "no_such_folder"))
    with pytest.raises(ValueError, match="Invalid --output-dir"):
        validate_inputs(args)

def test_main_cleanup_popular_needs_library_format(tmp_path, monkeypatch):
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'cleanup', '--library-type', 'popular',
                                     '--dir', str(music_dir), '--dry-run',
                                     '--log-file', str(tmp_path / "c.log")])
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    assert "--library-format is required" in (tmp_path / "c.log").read_text()

def test_main_cleanup_lossy_writes_reports_to_output_dir(tmp_path, monkeypatch):
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    reports = tmp_path / "reports"
    reports.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'cleanup', '--library-type', 'popular',
                                     '--library-format', 'lossy', '--dir', str(music_dir),
                                     '--output-dir', str(reports), '--dry-run',
                                     '--log-file', str(tmp_path / "c.log")])
    main()
    assert (reports / "cleanup_tags.csv").exists()
    assert not (reports / "cleanup_padding.csv").exists()

def test_validate_inputs_catalog_rejects_missing_output_dir(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='catalog', library_type='popular', library_format='lossy', dir=str(valid_dir),
                     db=str(output_excel.parent / "catalog.db"), prune=False,
                     output_dir=str(valid_dir / "no_such_folder"))
    with pytest.raises(ValueError, match="Invalid --output-dir"):
        validate_inputs(args)

def test_main_catalog_lossy_end_to_end(tmp_path, monkeypatch):
    from tests.conftest import POPULAR_FRAMES, make_mp3
    library = tmp_path / "Lossy"
    make_mp3(library / "Electronic" / "Electronic" / "Orb, The" / "[1991] Ultraworld" / "01 - Clouds.mp3",
             POPULAR_FRAMES)
    db_path = tmp_path / "catalog-lossy.db"
    monkeypatch.setattr('sys.argv', ['tagger.py', 'catalog', '--library-type', 'popular',
                                     '--library-format', 'lossy', '--dir', str(library),
                                     '--db', str(db_path), '--jobs', '2', '--rehash',
                                     '--log-file', str(tmp_path / "c.log")])
    main()
    assert db_path.exists()
    assert "Hashed the audio of 1 MP3 file(s)" in (tmp_path / "c.log").read_text()

def test_main_requires_library_type(tmp_path, monkeypatch):
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'cleanup', '--dir', str(music_dir)])
    with pytest.raises(SystemExit):
        main()

def test_main_standardize_popular_needs_library_format(tmp_path, monkeypatch):
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'standardize', '--library-type', 'popular',
                                     '--mode', 'dry-run', '--dir', str(music_dir),
                                     '--log-file', str(tmp_path / "s.log")])
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    assert "--library-format is required" in (tmp_path / "s.log").read_text()

def test_main_standardize_classical_rejects_lossy(tmp_path, monkeypatch):
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'standardize', '--library-type', 'classical',
                                     '--library-format', 'lossy', '--mode', 'dry-run',
                                     '--dir', str(music_dir), '--log-file', str(tmp_path / "s.log")])
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    assert "supports only --library-format lossless" in (tmp_path / "s.log").read_text()

def test_main_standardize_lossy_writes_reports_to_output_dir(tmp_path, monkeypatch):
    from tests.conftest import POPULAR_FRAMES, make_mp3
    library = tmp_path / "Lossy"
    make_mp3(library / "Rock" / "Rock" / "Oysterhead" / "[2001] The Grand Pecking Order" / "01 - Little Faces.mp3",
             POPULAR_FRAMES)
    reports = tmp_path / "reports"
    reports.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'standardize', '--library-type', 'popular',
                                     '--library-format', 'lossy', '--mode', 'dry-run',
                                     '--dir', str(library / "Rock"), '--output-dir', str(reports),
                                     '--log-file', str(tmp_path / "s.log")])
    main()
    assert (reports / "standardize.csv").exists()
    assert (reports / "standardize_titles.csv").read_text(encoding='utf-8-sig').splitlines() == [
        'original_title,new_title', 'Little Faces,',
    ]
    assert "Found 1 album(s)" in (tmp_path / "s.log").read_text()

def test_main_standardize_rejects_missing_output_dir(tmp_path, monkeypatch):
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'standardize', '--library-type', 'popular',
                                     '--library-format', 'lossy', '--mode', 'dry-run',
                                     '--dir', str(music_dir), '--output-dir', str(tmp_path / "nope"),
                                     '--log-file', str(tmp_path / "s.log")])
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    assert "Invalid --output-dir" in (tmp_path / "s.log").read_text()

@pytest.mark.parametrize('command', ['convert-flac-to-flac', 'convert-flac-to-mp3'])
def test_validate_inputs_convert_rejects_missing_output_dir(tmp_path, command):
    args = Namespace(command=command, library_type='popular', dir=str(tmp_path), file_list=None,
                     output_dir=str(tmp_path / "no_such_folder"))
    with pytest.raises(ValueError, match="Invalid --output-dir"):
        validate_inputs(args)

def _mirror_argv(tmp_path, *extra):
    lossy = tmp_path / "Lossy"
    lossless = tmp_path / "Lossless"
    lossy.mkdir(exist_ok=True)
    lossless.mkdir(exist_ok=True)
    return ['tagger.py', 'mirror', '--lossy-holds', 'all', '--dir', str(lossy),
            '--lossless-root', str(lossless), '--log-file', str(tmp_path / "m.log"), *extra]

def test_main_mirror_refuses_classical(tmp_path, monkeypatch):
    monkeypatch.setattr('sys.argv', _mirror_argv(tmp_path, '--library-type', 'classical', '--mode', 'dry-run'))
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    assert "supports only --library-type popular" in (tmp_path / "m.log").read_text()

def test_main_mirror_needs_the_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr('sys.argv', _mirror_argv(tmp_path, '--library-type', 'popular', '--mode', 'dry-run'))
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    assert "Catalog database not found" in (tmp_path / "m.log").read_text()

def _mirror_catalogs(tmp_path):
    from tests.test_mirror import YES, make_catalog, rows_of
    lossless, lossy = str(tmp_path / "Lossless"), str(tmp_path / "Lossy")
    make_catalog(f"{lossless}/catalog.db", lossless, {YES: rows_of()}, '.flac')
    make_catalog(f"{lossy}/catalog.db", lossy, {YES: rows_of()}, '.mp3')
    return YES, lossless, lossy

def test_main_mirror_lists_are_for_live_mode_only(tmp_path, monkeypatch):
    _mirror_argv(tmp_path)
    _mirror_catalogs(tmp_path)
    argv = _mirror_argv(tmp_path, '--library-type', 'popular', '--mode', 'dry-run',
                        '--file-list-out', str(tmp_path / "files.txt"))
    monkeypatch.setattr('sys.argv', argv)
    with pytest.raises(SystemExit):
        main()
    assert "used only with --mode live" in (tmp_path / "m.log").read_text()

def test_main_mirror_lists_are_not_used_with_lossy_holds_unique(tmp_path, monkeypatch):
    _mirror_argv(tmp_path)
    _mirror_catalogs(tmp_path)
    argv = _mirror_argv(tmp_path, '--library-type', 'popular', '--mode', 'live',
                        '--file-list-out', str(tmp_path / "files.txt"))
    argv[argv.index('all')] = 'unique'
    monkeypatch.setattr('sys.argv', argv)
    with pytest.raises(SystemExit):
        main()
    assert "used only with --lossy-holds all" in (tmp_path / "m.log").read_text()

def test_main_mirror_needs_lossy_holds(tmp_path, monkeypatch):
    argv = _mirror_argv(tmp_path, '--library-type', 'popular', '--mode', 'dry-run')
    del argv[argv.index('--lossy-holds'):argv.index('--lossy-holds') + 2]
    monkeypatch.setattr('sys.argv', argv)
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 2

def test_main_mirror_apply_mode_is_gone(tmp_path, monkeypatch):
    monkeypatch.setattr('sys.argv', _mirror_argv(tmp_path, '--library-type', 'popular', '--mode', 'apply'))
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 2

def test_main_mirror_dry_run_end_to_end(tmp_path, monkeypatch):
    _mirror_argv(tmp_path)
    yes, lossless, lossy = _mirror_catalogs(tmp_path)
    from tests.test_mirror import TRACKS, make_catalog, rows_of
    make_catalog(f"{lossy}/catalog.db", lossy, {yes: rows_of(TRACKS[:2])}, '.mp3')
    monkeypatch.setattr('sys.argv', _mirror_argv(tmp_path, '--library-type', 'popular', '--mode', 'dry-run'))
    main()
    report = (tmp_path / "Lossy" / "mirror.csv").read_text(encoding='utf-8-sig')
    assert yes in report and 'missing-track' in report
    assert "1 Lossless album(s) are not mirrored" in (tmp_path / "m.log").read_text()
