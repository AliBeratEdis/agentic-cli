import pytest
from pathlib import Path
from workspace_utils import (
    normalize_rel,
    validate_path,
    is_ignored_or_sensitive,
    verify_written_code,
)


def test_normalize_rel_preserves_dotfiles():
    assert normalize_rel("./.env") == ".env"
    assert normalize_rel("./.gitignore") == ".gitignore"
    assert normalize_rel(".\\src\\App.js") == "src/App.js"


def test_validate_path_blocks_traversal_and_prefix_bypass(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    evil = tmp_path / "workspace-evil"
    evil.mkdir()

    assert validate_path(ws, "src/index.js") == (ws / "src/index.js").resolve()

    with pytest.raises(ValueError):
        validate_path(ws, "../workspace-evil/hack.py")


def test_is_ignored_or_sensitive_checks_relative_parts_only(tmp_path: Path):
    # Üst klasör adı "venv" olsa bile çalışma alanı içindeki dosyalar yok sayılmamalı
    parent_venv = tmp_path / "venv" / "my_project"
    parent_venv.mkdir(parents=True)
    app_file = parent_venv / "main.py"
    app_file.write_text("print(1)", encoding="utf-8")
    env_file = parent_venv / ".env"
    env_file.write_text("SECRET=123", encoding="utf-8")

    assert is_ignored_or_sensitive(app_file, parent_venv) is False
    assert is_ignored_or_sensitive(env_file, parent_venv) is True


def test_verify_written_code_catches_python_syntax_error(tmp_path: Path):
    bad_py = tmp_path / "broken.py"
    bad_py.write_text("def foo(\n    return 1", encoding="utf-8")

    errors = verify_written_code(tmp_path, ["broken.py"])
    assert len(errors) == 1
    assert "Python syntax error" in errors[0]
