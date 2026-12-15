from pathlib import Path

import pytest

import orchestrator as orch


class FakeCrew:
    outputs: list = []

    def __init__(self, *args, **kwargs):
        pass

    def kickoff(self):
        return FakeCrew.outputs.pop(0)


class FakeTask:
    def __init__(self, *args, **kwargs):
        self.description = kwargs.get("description")


class FakeAgent:
    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs


@pytest.fixture(autouse=True)
def fake_crewai(monkeypatch):
    monkeypatch.setattr(orch, "Crew", FakeCrew)
    monkeypatch.setattr(orch, "Task", FakeTask)
    monkeypatch.setattr(orch, "Agent", FakeAgent)
    FakeCrew.outputs = []
    yield


def block(path, body):
    return f"<<<FILE: {path}>>>\n{body}\n<<<END>>>"


def test_parse_plan_handles_fences_and_trailing_commas():
    raw = '```json\n{"project_grand_goal": "g", "domains": {"code_architecture": [],},}\n```'
    assert orch.parse_hierarchical_plan(raw)["project_grand_goal"] == "g"
    with pytest.raises(ValueError):
        orch.parse_hierarchical_plan("no json here")


def test_self_heal_does_not_duplicate_appended_chunks(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "util.js").write_text("export const u = 1;")
    (tmp_path / "src" / "a.js").write_text("const a = 1;")
    FakeCrew.outputs = [
        block("src/a.js", "import x from './missing';\nconst bad = 2;"),
        block("src/a.js", "import { u } from './util';\nconst b = 2;"),
    ]
    written, _ = orch._run_code_with_self_heal(object(), tmp_path, "src/a.js", "desc", append=True)
    text = (tmp_path / "src" / "a.js").read_text()
    assert written == ["src/a.js"]
    assert text.count("const b = 2;") == 1
    assert "bad" not in text and "missing" not in text
    assert text.startswith("const a = 1;")


def test_self_heal_protected_file_is_never_overwritten(tmp_path):
    (tmp_path / "big.js").write_text("ORIGINAL")
    FakeCrew.outputs = [block("big.js", "const x = 1;")]
    written, _ = orch._run_code_with_self_heal(object(), tmp_path, "big.js", "desc", append=False, protected={"big.js"})
    assert (tmp_path / "big.js").read_text() == "ORIGINAL"
    assert (tmp_path / "big.js.proposed").exists()


def test_step_context_flags_truncated_targets_and_hides_secrets(tmp_path):
    (tmp_path / "small.js").write_text("const a = 1;")
    (tmp_path / "big.js").write_text("x" * (orch.MAX_TARGET_CONTEXT_CHARS + 50))
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456")
    task = {"context_files": [".env"]}
    ctx, trunc = orch._build_step_context(tmp_path, task, "small.js", 1, [], {})
    assert trunc is False and "sk-abcdefghij" not in ctx
    _, trunc = orch._build_step_context(tmp_path, {"context_files": []}, "big.js", 1, [], {})
    assert trunc is True


def test_depends_on_task_ids_resolve_to_written_files(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "api.js").write_text("export const fetchAll = () => 1;")
    completed = {"src/api.js": "export const fetchAll = () => 1;"}
    ctx, _ = orch._build_step_context(
        tmp_path, {"context_files": []}, "src/screen.js", 1, ["CODE-01"], completed, {"CODE-01": ["src/api.js"]}
    )
    assert "COMPLETED DEPENDENCY (src/api.js)" in ctx
    assert "fetchAll" in ctx


def test_architect_retries_with_error_feedback(tmp_path):
    good = '{"project_grand_goal": "g", "domains": {"code_architecture": []}}'
    FakeCrew.outputs = ["not json", "<think>unfinished", good]
    plan = orch._plan_with_retries(object(), tmp_path, "PROMPT")
    assert plan["project_grand_goal"] == "g"
    assert FakeCrew.outputs == []


def test_architect_gives_up_after_three_attempts(tmp_path):
    FakeCrew.outputs = ["bad", "bad", "bad"]
    assert orch._plan_with_retries(object(), tmp_path, "PROMPT") is None


def test_full_fast_track_pipeline_end_to_end(tmp_path, monkeypatch):
    import subprocess
    import workspace_utils as wu

    monkeypatch.setenv("ARCH_RUN_SCRIPTS", "0")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.js").write_text("const a = 1;")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456")
    prd = {
        "goal": "Fix [bold]bracket[/bold] goal",
        "exclusions": "None",
        "is_small_fix": True,
        "verified_changes": [{
            "target_file": "src/a.js", "root_cause": "[x]", "exact_instruction": "add icon",
            "context_files": [".env"],
        }],
    }
    FakeCrew.outputs = [block("src/a.js", "const icon = require('../assets/icon.png');\nexport default icon;")]
    orch.execute_pipeline({"CODE": object(), "DOC": object(), "ARCHITECT": object()}, tmp_path, "free_local", prd)

    assert "icon" in (tmp_path / "src" / "a.js").read_text()
    assert (tmp_path / "assets" / "icon.png").exists()
    if wu.git_available():
        log = subprocess.run(["git", "log", "--format=%s"], cwd=tmp_path, capture_output=True, text=True).stdout.splitlines()
        assert len(log) == 2 and log[1].startswith("Arch Studio: snapshot before")
        assert ".env" not in subprocess.run(["git", "ls-files"], cwd=tmp_path, capture_output=True, text=True).stdout
    logs = list((tmp_path / ".studio_logs").glob("*.md"))
    assert logs
    assert all("sk-abcdefghij" not in f.read_text() for f in logs)
