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
from argparse import Namespace
from src.tagger import main, validate_inputs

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
                     file_list=None, dry_run=False, output_file=None)
    with pytest.raises(ValueError, match=f"The '{command}' command supports only --library-type classical."):
        validate_inputs(args)

@pytest.mark.parametrize('command', ['read', 'write', 'standardize'])
def test_validate_inputs_allows_classical_for_classical_only_commands(command, setup_directories_and_files):
    valid_dir, input_excel, output_excel = setup_directories_and_files
    args = Namespace(command=command, library_type='classical',
                     dir=str(valid_dir), excel_in=str(input_excel), excel_out=str(output_excel),
                     file_list=None, dry_run=False,
                     output_file=str(output_excel.parent / "review.csv"))
    validate_inputs(args)

def test_validate_inputs_allows_popular_for_catalog(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='catalog', library_type='popular', dir=str(valid_dir),
                     db=str(output_excel.parent / "catalog.db"), prune=False)
    validate_inputs(args)

def test_validate_inputs_standardize_popular_bare_dir_is_live_mode_valid(setup_directories_and_files):
    # bare --dir (no --dry-run, no --file-list) is the live one-pass rename
    # mode -- not an error, the same as it already is for classical. It does
    # need --output-file for the manual-review report.
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='standardize', library_type='popular',
                     dir=str(valid_dir), file_list=None, dry_run=False,
                     output_file=str(output_excel.parent / "review.csv"))
    validate_inputs(args)


def test_validate_inputs_standardize_live_run_requires_output_file(setup_directories_and_files):
    valid_dir, _, _ = setup_directories_and_files
    args = Namespace(command='standardize', library_type='popular',
                     dir=str(valid_dir), file_list=None, dry_run=False, output_file=None)
    with pytest.raises(ValueError, match="--output-file is required for a live run"):
        validate_inputs(args)

def test_validate_inputs_standardize_popular_dry_run_valid(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    output_file = output_excel.parent / "report.csv"
    args = Namespace(command='standardize', library_type='popular',
                     dir=str(valid_dir), file_list=None, dry_run=True, output_file=str(output_file))
    validate_inputs(args)

def test_validate_inputs_standardize_popular_file_list_valid(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    file_list = output_excel.parent / "report.csv"
    file_list.write_text("type,path,status\n")
    args = Namespace(command='standardize', library_type='popular',
                     dir=str(valid_dir), file_list=str(file_list), dry_run=False, output_file=None)
    validate_inputs(args)

def test_validate_inputs_standardize_classical_bare_dir_live_mode_valid(setup_directories_and_files):
    # Classical's bare --dir live mode (no --dry-run, no --file-list) is
    # valid; it needs --output-file for the manual-review report.
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='standardize', library_type='classical',
                     dir=str(valid_dir), file_list=None, dry_run=False,
                     output_file=str(output_excel.parent / "review.csv"))
    validate_inputs(args)

def test_validate_inputs_standardize_scope_file_valid(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    scope_file = output_excel.parent / "scope.csv"
    scope_file.write_text("type,path,status\n")
    args = Namespace(command='standardize', library_type='popular',
                     dir=str(valid_dir), file_list=None, dry_run=False,
                     output_file=str(output_excel.parent / "review.csv"),
                     scope_file=str(scope_file))
    validate_inputs(args)

def test_validate_inputs_standardize_scope_file_missing_rejected(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    args = Namespace(command='standardize', library_type='popular',
                     dir=str(valid_dir), file_list=None, dry_run=False,
                     output_file=str(output_excel.parent / "review.csv"),
                     scope_file='/does/not/exist.csv')
    with pytest.raises(ValueError, match="Invalid or missing --scope-file"):
        validate_inputs(args)

def test_validate_inputs_standardize_scope_file_valid_for_classical(setup_directories_and_files):
    # --scope-file is supported by both library types (see plan-harmonize.md
    # section 9); classical accepts it the same as popular.
    valid_dir, _, output_excel = setup_directories_and_files
    scope_file = output_excel.parent / "scope.csv"
    scope_file.write_text("type,path,status\n")
    args = Namespace(command='standardize', library_type='classical',
                     dir=str(valid_dir), file_list=None, dry_run=False,
                     output_file=str(output_excel.parent / "review.csv"),
                     scope_file=str(scope_file))
    validate_inputs(args)

def test_validate_inputs_standardize_scope_file_rejects_file_list(setup_directories_and_files):
    valid_dir, _, output_excel = setup_directories_and_files
    scope_file = output_excel.parent / "scope.csv"
    scope_file.write_text("type,path,status\n")
    file_list = output_excel.parent / "report.csv"
    file_list.write_text("type,path,status\n")
    args = Namespace(command='standardize', library_type='popular',
                     dir=str(valid_dir), file_list=str(file_list), dry_run=False, output_file=None,
                     scope_file=str(scope_file))
    with pytest.raises(ValueError, match="Do not combine --scope-file"):
        validate_inputs(args)

def test_main_requires_library_type(tmp_path, monkeypatch):
    music_dir = tmp_path / "music"
    music_dir.mkdir()
    monkeypatch.setattr('sys.argv', ['tagger.py', 'cleanup', '--dir', str(music_dir)])
    with pytest.raises(SystemExit):
        main()
