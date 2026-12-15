import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

import workspace_utils as wu


def block(path: str, body: str) -> str:
    return f"<<<FILE: {path}>>>\n{body}\n<<<END>>>"


def test_normalize_rel_preserves_dotfiles():
    assert wu.normalize_rel("./.env") == ".env"
    assert wu.normalize_rel(".gitignore") == ".gitignore"
    assert wu.normalize_rel(".\\src\\App.js") == "src/App.js"
    assert wu.normalize_rel("././a/b.js") == "a/b.js"


def test_validate_path_blocks_traversal_and_prefix_bypass(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "ws-evil").mkdir()
    assert wu.validate_path(ws, "src/index.js") == (ws / "src/index.js").resolve()
    assert wu.validate_path(ws, ".env") == (ws / ".env").resolve()
    for bad in ("../ws-evil/x.py", "../x", "a/../../x"):
        with pytest.raises(PermissionError):
            wu.validate_path(ws, bad)


def test_ignored_dirs_use_workspace_relative_parts(tmp_path):
    ws = tmp_path / "venv" / "project"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "a.js").write_text("x")
    (ws / "node_modules").mkdir()
    (ws / "node_modules" / "b.js").write_text("x")
    assert wu.get_all_workspace_files(ws) == ["src/a.js"]


def test_sensitive_files_are_detected_and_hidden_from_snapshot(tmp_path):
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456")
    (tmp_path / "server.pem").write_text("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----")
    (tmp_path / ".env.example").write_text("OPENAI_API_KEY=")
    (tmp_path / "app.js").write_text('const apiKey = "sk-abcdefghijklmnopqrstuvwxyz123456";\nconst ok = 1;')
    assert wu.is_sensitive_file(".env") and wu.is_sensitive_file("config/server.pem")
    assert not wu.is_sensitive_file(".env.example")
    snap = wu.get_workspace_snapshot(tmp_path)
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in snap
    assert "BEGIN PRIVATE KEY" not in snap
    assert "content hidden" in snap
    assert wu.REDACTION_PLACEHOLDER in snap
    assert "const ok = 1;" in snap


def test_redaction_leaves_normal_code_alone():
    code = "const token = getToken();\nconst title = 'Hello world';\nlet password = userInput;"
    assert wu.redact_secrets(code) == code


def test_extract_writes_and_rejects_traversal(tmp_path):
    out = wu.extract_and_write_file_blocks(tmp_path, block("src/a.js", "const a = 1;") + "\n" + block("../evil.js", "x"))
    assert out == ["src/a.js"]
    assert not (tmp_path.parent / "evil.js").exists()


def test_dotfile_targets_keep_their_name(tmp_path):
    out = wu.extract_and_write_file_blocks(tmp_path, block(".gitignore", "node_modules/"))
    assert out == [".gitignore"] and (tmp_path / ".gitignore").exists()


def test_append_and_restore_backups_prevents_duplicates(tmp_path):
    (tmp_path / "a.js").write_text("part1")
    backups = {}
    wu.extract_and_write_file_blocks(tmp_path, block("a.js", "bad2"), append=True, backups=backups)
    assert (tmp_path / "a.js").read_text() == "part1\n\nbad2"
    wu.restore_backups(tmp_path, backups)
    assert (tmp_path / "a.js").read_text() == "part1"
    wu.extract_and_write_file_blocks(tmp_path, block("a.js", "good2"), append=True, backups=backups)
    assert (tmp_path / "a.js").read_text() == "part1\n\ngood2"


def test_restore_removes_files_that_did_not_exist(tmp_path):
    backups = {}
    wu.extract_and_write_file_blocks(tmp_path, block("new.js", "x"), backups=backups)
    wu.restore_backups(tmp_path, backups)
    assert not (tmp_path / "new.js").exists()


def test_protected_and_placeholder_outputs_never_overwrite(tmp_path):
    (tmp_path / "big.js").write_text("ORIGINAL")
    (tmp_path / "cfg.js").write_text("ORIGINAL")
    (tmp_path / ".env").write_text("KEY=real")
    wu.extract_and_write_file_blocks(tmp_path, block("big.js", "short"), protected={"big.js"})
    wu.extract_and_write_file_blocks(tmp_path, block("cfg.js", f'k = "{wu.REDACTION_PLACEHOLDER}"'))
    wu.extract_and_write_file_blocks(tmp_path, block(".env", "KEY=changed"))
    assert (tmp_path / "big.js").read_text() == "ORIGINAL"
    assert (tmp_path / "big.js.proposed").read_text() == "short"
    assert (tmp_path / "cfg.js").read_text() == "ORIGINAL"
    assert (tmp_path / "cfg.js.proposed").exists()
    assert (tmp_path / ".env").read_text() == "KEY=real"
    assert (tmp_path / ".env.proposed").exists()


def test_execute_script_timeout_is_handled(tmp_path):
    (tmp_path / "slow.py").write_text("import time\ntime.sleep(10)")
    start = time.time()
    out = wu.execute_python_script(tmp_path, "slow.py", timeout=1)
    assert "TIMEOUT" in out and time.time() - start < 8


def test_execute_script_has_scrubbed_env_and_no_stdin(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    (tmp_path / "env.py").write_text("import os\nprint('KEY=', os.environ.get('OPENAI_API_KEY'))")
    (tmp_path / "ask.py").write_text("input('x')")
    assert "KEY= None" in wu.execute_python_script(tmp_path, "env.py")
    assert "EOFError" in wu.execute_python_script(tmp_path, "ask.py")
    assert wu.execute_python_script(tmp_path, "../x.py").startswith("Error")


def test_verify_python_syntax(tmp_path):
    (tmp_path / "bad.py").write_text("def f(\n    return 1")
    (tmp_path / "ok.py").write_text("x = 1")
    errs = wu.verify_written_code(tmp_path, ["bad.py", "ok.py"])
    assert len(errs) == 1 and "Python syntax error" in errs[0]


def test_verify_js_imports_and_typescript(tmp_path):
    (tmp_path / "util.js").write_text("export const a = 1;")
    (tmp_path / "ok.js").write_text("import { a } from './util';\nexport default a;")
    (tmp_path / "missing.js").write_text("import x from './nope';")
    (tmp_path / "ts.js").write_text("const n: number = 1;\nexport default n;")
    errs = wu.verify_written_code(tmp_path, ["ok.js", "missing.js", "ts.js"])
    text = "\n".join(errs)
    assert "ok.js" not in text
    assert "'./nope'" in text
    assert "TypeScript" in text


def test_jsx_text_and_components_are_not_false_positives(tmp_path):
    (tmp_path / "Screen.js").write_text(
        "import React from 'react';\nimport { Text } from 'react-native';\n"
        "export default function Screen() {\n  return <Text>Type: string</Text>;\n}\n"
    )
    assert wu.verify_written_code(tmp_path, ["Screen.js"]) == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_node_check_catches_plain_js_syntax_error(tmp_path):
    (tmp_path / "broken.js").write_text("export const a = ;")
    errs = wu.verify_written_code(tmp_path, ["broken.js"])
    assert any("Node syntax check failed" in e for e in errs)


def test_clean_model_reply_strips_unclosed_think_and_does_not_fake_success():
    assert wu.clean_model_reply("<think>reasoning that never ends") == ""
    assert wu.clean_model_reply("<think>x</think>answer") == "answer"
    assert wu.clean_model_reply("") == ""


def test_resolve_path_does_not_hijack_new_files(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "index.js").write_text("x")
    assert wu.resolve_real_workspace_path(tmp_path, "lib/index.js", is_existing_target=False) == "lib/index.js"
    assert wu.resolve_real_workspace_path(tmp_path, "lib/index.js", is_existing_target=True) == "src/index.js"
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "index.js").write_text("y")
    assert wu.resolve_real_workspace_path(tmp_path, "other/index.js", is_existing_target=True) == "other/index.js"


def test_ground_spec_does_not_fuzzy_match_when_not_revision(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "utils.js").write_text("x")
    raw = '{"is_revision": false, "goal": "g", "changes": [{"target_file": "lib/utils.js"}]}'
    spec = wu.ground_and_validate_spec(tmp_path, raw)
    assert spec["verified_changes"][0]["target_file"] == "lib/utils.js"
    assert spec["is_small_fix"] is False


@pytest.mark.skipif(not wu.git_available(), reason="git not installed")
def test_git_snapshot_and_undo(tmp_path):
    (tmp_path / "a.txt").write_text("v1")
    (tmp_path / ".env").write_text("SECRET=1")
    ok, _ = wu.git_snapshot(tmp_path, "before", allow_empty=True)
    assert ok
    tracked = subprocess.run(["git", "ls-files"], cwd=tmp_path, capture_output=True, text=True).stdout
    assert "a.txt" in tracked and ".env" not in tracked
    (tmp_path / "a.txt").write_text("v2")
    (tmp_path / "b.txt").write_text("new")
    ok, _ = wu.git_snapshot(tmp_path, "after")
    assert ok
    ok, info = wu.git_snapshot(tmp_path, "again")
    assert not ok and "no changes" in info
    subprocess.run(["git", "reset", "--hard", "HEAD~1"], cwd=tmp_path, capture_output=True, check=True)
    assert (tmp_path / "a.txt").read_text() == "v1"
    assert not (tmp_path / "b.txt").exists()
    assert (tmp_path / ".env").exists()


def test_missing_assets_resolve_relative_references(tmp_path):
    (tmp_path / "src" / "screens").mkdir(parents=True)
    (tmp_path / "src" / "screens" / "Home.js").write_text("const i = require('../../assets/icon.png');\nconst s = require('../splash.png');")
    (tmp_path / "app.json").write_text('{"icon": "./assets/app.png"}')
    assert wu.find_missing_visual_assets(tmp_path) == ["assets/app.png", "assets/icon.png"]


def test_verify_ignores_media_requires(tmp_path):
    (tmp_path / "a.js").write_text("const i = require('./assets/not-yet.png');")
    assert wu.verify_written_code(tmp_path, ["a.js"]) == []
