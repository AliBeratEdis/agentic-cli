import os
import re
import ast
import sys
import json
import time
import shutil
import subprocess
from pathlib import Path
from rich.markup import escape
from config import console

SENSITIVE_PATTERNS = {".env", ".pem", ".key", "id_rsa", "id_ed25519", "secrets"}
IGNORED_DIRS = {".git", "node_modules", ".idea", ".expo", "__pycache__", ".venv", "venv", "archive", ".studio_logs"}
NON_CODE_EXTS = {".json", ".md", ".txt", ".yml", ".yaml", ".toml", ".ini", ".env", ".csv", ".png", ".jpg", ".jpeg", ".webp", ".svg"}

def log_agent_trace(workspace_dir: Path, stage: str, agent_name: str, prompt: str, raw_response: str, cleaned_response: str, elapsed: float):
    log_dir = workspace_dir / ".studio_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"{ts}_{stage}_{agent_name}.md"

    think_blocks = re.findall(r"<(?:think|thought)>(.*?)</(?:think|thought)>", raw_response, flags=re.DOTALL | re.IGNORECASE)
    think_text = "\n\n---\n\n".join(t.strip() for t in think_blocks) if think_blocks else "(No <think> block produced)"

    content = (
        f"# Agent Trace: {agent_name} ({stage})\n"
        f"- **Timestamp:** {ts}\n"
        f"- **Duration:** {elapsed:.2f}s\n\n"
        f"## 1. Thinking Process (<think>)\n```text\n{think_text}\n```\n\n"
        f"## 2. Cleaned Output Passed to Next Stage\n```text\n{cleaned_response}\n```\n\n"
        f"## 3. Raw Model Output\n```text\n{raw_response}\n```\n\n"
        f"## 4. Prompt Sent to Agent\n```text\n{prompt}\n```\n"
    )
    log_file.write_text(content, encoding="utf-8")


def clean_model_reply(raw_text: str) -> str:
    cleaned = re.sub(r"<(think|thought)>.*?</\1>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = re.sub(r"<(think|thought)>.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = re.sub(r"<\|thought\|>.*?<\|/thought\|>", "", cleaned, flags=re.DOTALL).strip()
    cleaned = re.sub(r"<\|/?thought\|>", "", cleaned).strip()
    return cleaned

def normalize_rel(p: str) -> str:
    p = p.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p

def is_ignored_or_sensitive(file_path: Path, workspace_dir: Path) -> bool:
    try:
        rel_parts = file_path.resolve().relative_to(workspace_dir.resolve()).parts
    except ValueError:
        return True

    if any(part in IGNORED_DIRS for part in rel_parts):
        return True

    name_lower = file_path.name.lower()
    if any(name_lower.startswith(s) or name_lower.endswith(s) for s in SENSITIVE_PATTERNS):
        return True
    return False

def validate_path(workspace_dir: Path, rel_path: str) -> Path:
    clean_rel = normalize_rel(rel_path)
    if not clean_rel or clean_rel.startswith("/") or ".." in Path(clean_rel).parts:
        raise ValueError(f"Invalid or unsafe path: {rel_path}")

    ws_resolved = workspace_dir.resolve()
    target = (ws_resolved / clean_rel).resolve()

    if not target.is_relative_to(ws_resolved):
        raise ValueError(f"Path traversal blocked: {rel_path}")
    return target


def get_all_workspace_files(workspace_dir: Path) -> list[str]:
    ignored_files = {"package-lock.json", "yarn.lock", ".Rhistory"}
    return sorted([
        str(p.relative_to(workspace_dir))
        for p in workspace_dir.rglob("*")
        if p.is_file()
        and not is_ignored_or_sensitive(p, workspace_dir)
        and p.name not in ignored_files
    ])


def get_file_tree(workspace_dir: Path) -> str:
    files = get_all_workspace_files(workspace_dir)
    return "\n".join(f"- {f}" for f in files) if files else "Workspace is currently empty."


def _resolve_import_to_workspace_file(workspace_dir: Path, source_file: str, imp_path: str) -> str:
    if not imp_path.startswith("."):
        return ""
    base = (workspace_dir / source_file).parent / imp_path
    exts = ("", ".js", ".jsx", ".ts", ".tsx", "/index.js", "/index.tsx")
    for ext in exts:
        candidate = Path(str(base.resolve()) + ext)
        if candidate.exists() and candidate.is_file():
            try:
                return str(candidate.relative_to(workspace_dir.resolve()))
            except ValueError:
                return ""
    return ""

def is_source_code_file(file_path: str) -> bool:
    suffix = Path(file_path).suffix.lower()
    return bool(suffix) and suffix not in NON_CODE_EXTS

def build_export_contracts(workspace_dir: Path, target_file: str, relevant_files: list[str] | None = None) -> str:
    if not is_source_code_file(target_file):
        return ""

    clean_target = normalize_rel(target_file)
    allowed = set()
    for rf in (relevant_files or []):
        clean = normalize_rel(rf)
        if clean and clean != clean_target:
            allowed.add(clean)

    target_path = workspace_dir / clean_target
    if target_path.exists() and target_path.is_file():
        try:
            content = target_path.read_text(encoding="utf-8")
            import_re = re.compile(r"""(?:import\s+.*?\s+from\s+|require\()\s*['"](\.[^'"]+)['"]""")
            for imp_path in import_re.findall(content):
                resolved = _resolve_import_to_workspace_file(workspace_dir, clean_target, imp_path)
                if resolved and resolved != clean_target:
                    allowed.add(resolved)
        except Exception:
            pass

    if not allowed:
        return ""

    sig_prefixes = ("export ", "def ", "class ", "async def ", "pub fn ", "pub struct ", "func ")
    contracts = []
    for f in sorted(allowed):
        if not is_source_code_file(f):
            continue
        p = workspace_dir / f
        if not p.exists():
            continue
        try:
            text = p.read_text(encoding="utf-8")
            lines = [line.strip() for line in text.splitlines() if line.strip().startswith(sig_prefixes)]
            if lines:
                contracts.append(f"- `{f}` public signatures:\n  " + "\n  ".join(lines[:15]))
        except Exception:
            continue

    return "\n".join(contracts)


def build_relative_import_cheatsheet(workspace_dir: Path, target_file: str) -> str:
    target_dir = (workspace_dir / target_file).parent
    lines = []
    for f in get_all_workspace_files(workspace_dir):
        if f == target_file or not f.endswith((".js", ".jsx", ".ts", ".tsx")):
            continue
        rel = os.path.relpath(workspace_dir / f, target_dir)
        rel_no_ext = re.sub(r"\.(js|jsx|ts|tsx)$", "", rel).replace("\\", "/")
        if not rel_no_ext.startswith("."):
            rel_no_ext = f"./{rel_no_ext}"
        lines.append(f"- To import `{f}` -> use `'{rel_no_ext}'`")
    return "\n".join(lines) if lines else "No local JS/TS modules available."


def resolve_real_workspace_path(workspace_dir: Path, target_file: str, is_existing_target: bool = False) -> str:
    clean_target = normalize_rel(target_file)
    exact_path = validate_path(workspace_dir, clean_target)

    if exact_path.exists() or not is_existing_target:
        return clean_target

    target_name = Path(clean_target).name
    matches = [
        p.relative_to(workspace_dir.resolve()).as_posix()
        for p in workspace_dir.resolve().rglob("*")
        if p.is_file() and not is_ignored_or_sensitive(p, workspace_dir) and p.name == target_name
    ]
    if len(matches) == 1:
        return matches[0]
    return clean_target


def ground_and_validate_spec(workspace_dir: Path, raw_spec_json: str) -> dict:
    cleaned = clean_model_reply(raw_spec_json)
    start = cleaned.find("{")
    end = cleaned.rfind("}") + 1
    if start == -1 or end <= start:
        return {"goal": cleaned, "is_small_fix": False, "verified_changes": [], "exclusions": "", "raw_prd": cleaned}

    try:
        data = json.loads(cleaned[start:end])
    except Exception:
        return {"goal": cleaned, "is_small_fix": False, "verified_changes": [], "exclusions": "", "raw_prd": cleaned}

    is_revision = bool(data.get("is_revision", False))
    verified_changes = []
    for item in data.get("changes", []):
        real_file = resolve_real_workspace_path(workspace_dir, item.get("target_file", ""), is_existing_target=is_revision)
        if not real_file:
            continue
        verified_changes.append({
            "target_file": real_file,
            "exists_on_disk": (workspace_dir / real_file).exists(),
            "root_cause": item.get("root_cause", ""),
            "exact_instruction": item.get("exact_instruction", ""),
            "context_files": [
                resolve_real_workspace_path(workspace_dir, cf, is_existing_target=True)
                for cf in item.get("context_files", [])
                if resolve_real_workspace_path(workspace_dir, cf, is_existing_target=True)
            ]
        })

    is_small_fix = is_revision and 1 <= len(verified_changes) <= 6 and all(c["exists_on_disk"] for c in verified_changes)

    return {
        "goal": data.get("goal", "Execute requested changes"),
        "is_small_fix": is_small_fix,
        "verified_changes": verified_changes,
        "exclusions": data.get("exclusions", ""),
        "raw_prd": json.dumps(data, indent=2)
    }

def extract_and_write_file_blocks(workspace_dir: Path, raw_text: str, append: bool = False) -> list[str]:
    pattern = re.compile(r"<<<FILE:\s*([^\n>]+?)>>>\s*\n(.*?)\n<<<END>>>", re.DOTALL)
    written = []
    for match in pattern.finditer(raw_text):
        rel_path = match.group(1).strip().strip("`\"'")
        content = match.group(2).strip()
        content = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n", "", content)
        content = re.sub(r"\n```\s*$", "", content)
        try:
            target = validate_path(workspace_dir, rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            if append and target.exists():
                existing = target.read_text(encoding="utf-8")
                target.write_text(f"{existing}\n\n{content}", encoding="utf-8")
            else:
                target.write_text(content, encoding="utf-8")
            written.append(str(target.relative_to(workspace_dir)))
        except Exception as e:
            console.print(f"[red]File write error ({escape(rel_path)}): {escape(str(e))}[/red]")
    return written

def verify_written_code(workspace_dir: Path, written_files: list[str]) -> list[str]:
    errors = []
    import_re = re.compile(r"""(?:import\s+[\s\S]*?\s+from\s+|import\s+|require\()\s*['"](\.[^'"]+)['"]""")
    ts_in_js_re = re.compile(
        r"(?:^\s*(?:export\s+)?(?:interface|type)\s+\w+|:\s*(?:Promise<|string\b|number\b|boolean\b|any\b|void\b)\s*[=;,)\n])",
        re.MULTILINE,
    )
    exts = ("", ".js", ".jsx", ".ts", ".tsx", "/index.js", "/index.jsx", "/index.ts", "/index.tsx")
    has_node = shutil.which("node") is not None

    for rel_file in written_files:
        file_path = workspace_dir / rel_file
        if not file_path.exists():
            continue

        suffix = file_path.suffix.lower()
        text = file_path.read_text(encoding="utf-8")

        if suffix == ".json":
            try:
                json.loads(text)
            except Exception as e:
                errors.append(f"{rel_file}: Invalid JSON syntax ({e})")
            continue

        if suffix == ".py":
            try:
                ast.parse(text, filename=rel_file)
            except SyntaxError as e:
                errors.append(f"{rel_file}: Python syntax error on line {e.lineno}: {e.msg}")
            continue

        if suffix not in (".js", ".jsx", ".ts", ".tsx"):
            continue

        for imp_path in import_re.findall(text):
            resolved_base = (file_path.parent / imp_path).resolve()
            if not any(Path(str(resolved_base) + ext).exists() for ext in exts):
                errors.append(f"{rel_file}: Import path '{imp_path}' does not exist on disk!")

        if suffix in (".js", ".jsx") and ts_in_js_re.search(text):
            errors.append(f"{rel_file}: TypeScript syntax detected inside a {suffix} file!")

        if suffix == ".js" and has_node:
            res = subprocess.run(["node", "--check", str(file_path)], capture_output=True, text=True)
            if res.returncode != 0:
                err_line = (res.stderr or "").strip().splitlines()[:3]
                errors.append(f"{rel_file}: Node syntax check failed -> {' | '.join(err_line)}")

    return errors


def get_workspace_snapshot(workspace_dir: Path, max_chars: int = 8000) -> str:
    ignored_files = {"package-lock.json", "yarn.lock", "DEVELOPMENT_LOG.md", ".Rhistory"}
    priority_names = {"ACTION_PLAN.md", "app.json", "app.config.js", "package.json", "App.js"}
    files = sorted(
        [
            p for p in workspace_dir.rglob("*")
            if p.is_file() and not is_ignored_or_sensitive(p, workspace_dir) and p.name not in ignored_files
        ],
        key=lambda p: (0 if p.name in priority_names else 1, str(p))
    )
    if not files:
        return "Workspace is currently empty."
    snapshot, total = [], 0
    for f in files:
        rel = str(f.relative_to(workspace_dir))
        try:
            text = f.read_text(encoding="utf-8")
            block = f"--- FILE: {rel} ---\n{text[:1500]}\n"
            if total + len(block) > max_chars:
                snapshot.append(f"--- FILE: {rel} (truncated) ---")
                continue
            snapshot.append(block)
            total += len(block)
        except Exception:
            snapshot.append(f"--- FILE: {rel} (binary) ---")
    return "\n".join(snapshot)


def find_missing_visual_assets(workspace_dir: Path) -> list[str]:
    text_exts = {".json", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".md"}
    asset_pattern = re.compile(r"['\"`]((?:\./)?(?:assets|images|img)/[^'\"`\s]+\.(?:png|jpg|jpeg|webp))['\"`]", re.IGNORECASE)
    referenced = set()
    for f in workspace_dir.rglob("*"):
        if f.is_file() and f.suffix.lower() in text_exts and not is_ignored_or_sensitive(f, workspace_dir):
            try:
                content = f.read_text(encoding="utf-8")
                for match in asset_pattern.findall(content):
                    referenced.add(normalize_rel(match))
            except Exception:
                continue
    return sorted([rel for rel in referenced if not (workspace_dir / rel).exists()])


def execute_python_script(script_path: Path, workspace_dir: Path, timeout: int = 30) -> tuple[bool, str]:
    safe_env = {
        k: v for k, v in os.environ.items()
        if not any(secret in k.upper() for secret in ("KEY", "TOKEN", "SECRET", "PASS"))
    }
    try:
        res = subprocess.run(
            [sys.executable, str(script_path)],
            cwd=str(workspace_dir),
            env=safe_env,
            capture_output=True,
            text=True,
            timeout=timeout
        )
        output = (res.stdout + "\n" + res.stderr).strip()
        return res.returncode == 0, output
    except subprocess.TimeoutExpired:
        return False, f"Execution timed out after {timeout}s (script may be waiting for input or running a server)."
    except Exception as e:
        return False, f"Execution error: {e}"

def create_workspace_git_snapshot(workspace_dir: Path, message: str = "chore: pre-agent snapshot") -> bool:
    if shutil.which("git") is None:
        return False
    try:
        git_dir = workspace_dir / ".git"
        if not git_dir.exists():
            subprocess.run(["git", "init"], cwd=str(workspace_dir), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "agent@local"], cwd=str(workspace_dir), capture_output=True)
            subprocess.run(["git", "config", "user.name", "Arch Studio"], cwd=str(workspace_dir), capture_output=True)

        gitignore = workspace_dir / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(".studio_logs/\n__pycache__/\nnode_modules/\n.env\n", encoding="utf-8")

        subprocess.run(["git", "add", "-A"], cwd=str(workspace_dir), capture_output=True, check=True)
        res = subprocess.run(["git", "commit", "-m", message], cwd=str(workspace_dir), capture_output=True, text=True)
        return res.returncode == 0
    except Exception:
        return False
