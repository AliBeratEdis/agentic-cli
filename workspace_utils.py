import os
import re
import ast
import sys
import json
import time
import fnmatch
import shutil
import tempfile
import subprocess
from pathlib import Path
from rich.markup import escape
from config import console

IGNORED_DIRS = {".git", "node_modules", ".idea", ".expo", "__pycache__", ".venv", "venv", "archive", ".studio_logs"}
NON_CODE_EXTS = {".json", ".md", ".txt", ".yml", ".yaml", ".toml", ".ini", ".env", ".csv", ".png", ".jpg", ".jpeg", ".webp", ".svg"}

SENSITIVE_NAME_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "secrets.*", "secret.*", "credentials*",
    ".npmrc", ".netrc", ".pypirc", "service-account*.json",
)
TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")
REDACTION_PLACEHOLDER = "***REDACTED_SECRET***"
REDACT_SECRETS = os.getenv("ARCH_REDACT_SECRETS", "1") != "0"

_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL)
_TOKEN_RES = [
    re.compile(p)
    for p in (
        r"sk-[A-Za-z0-9_\-]{20,}",
        r"AKIA[0-9A-Z]{16}",
        r"gh[pousr]_[A-Za-z0-9]{30,}",
        r"xox[baprs]-[A-Za-z0-9\-]{10,}",
        r"AIza[0-9A-Za-z_\-]{35}",
    )
]
_ASSIGN_RE = re.compile(r"""(?i)((?:api[_-]?key|secret|token|passw(?:or)?d)[\w-]*\s*[:=]\s*)(['"])([^'"\s]{8,})\2""")

SAFE_ENV_KEYS = {
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "COMSPEC", "PATHEXT",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "PYTHONIOENCODING",
}

DEFAULT_WORKSPACE_GITIGNORE = "node_modules/\n.expo/\n.venv/\nvenv/\n__pycache__/\n.studio_logs/\n.env\n.env.*\n"


def normalize_rel(path: str) -> str:
    p = (path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def validate_path(workspace_dir: Path, relative_path: str) -> Path:
    root = workspace_dir.resolve()
    target = (root / normalize_rel(relative_path)).resolve()
    if target != root and not target.is_relative_to(root):
        raise PermissionError("Access denied: Path is outside the allowed workspace.")
    return target


def is_sensitive_file(path: str) -> bool:
    name = Path(normalize_rel(str(path))).name.lower()
    if not name or name.endswith(TEMPLATE_SUFFIXES):
        return False
    return any(fnmatch.fnmatch(name, pat) for pat in SENSITIVE_NAME_PATTERNS)


def redact_secrets(text: str) -> str:
    if not REDACT_SECRETS or not text:
        return text
    text = _PRIVATE_KEY_RE.sub(REDACTION_PLACEHOLDER, text)
    for rx in _TOKEN_RES:
        text = rx.sub(REDACTION_PLACEHOLDER, text)
    return _ASSIGN_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTION_PLACEHOLDER}{m.group(2)}", text)


def read_context_file(path: Path, limit: int) -> tuple[str, bool]:
    if is_sensitive_file(path.name):
        return "(sensitive file - content hidden)", False
    text = path.read_text(encoding="utf-8")
    return redact_secrets(text)[:limit], len(text) > limit


def _is_ignored(workspace_dir: Path, p: Path) -> bool:
    try:
        parts = p.relative_to(workspace_dir).parts
    except ValueError:
        parts = p.parts
    return any(part in IGNORED_DIRS for part in parts)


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


def get_all_workspace_files(workspace_dir: Path) -> list[str]:
    ignored_files = {"package-lock.json", "yarn.lock", ".Rhistory"}
    return sorted([
        p.relative_to(workspace_dir).as_posix()
        for p in workspace_dir.rglob("*")
        if p.is_file()
        and not _is_ignored(workspace_dir, p)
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
                return candidate.relative_to(workspace_dir.resolve()).as_posix()
            except ValueError:
                return ""
    return ""


def is_source_code_file(file_path: str) -> bool:
    suffix = Path(file_path).suffix.lower()
    return bool(suffix) and suffix not in NON_CODE_EXTS


def build_export_contracts(workspace_dir: Path, target_file: str, relevant_files: list[str] | None = None) -> str:
    if not is_source_code_file(target_file):
        return ""

    target_norm = normalize_rel(target_file)
    allowed = set()
    for rf in (relevant_files or []):
        clean = normalize_rel(rf)
        if clean and clean != target_norm:
            allowed.add(clean)

    target_path = workspace_dir / target_norm
    if target_path.exists() and target_path.is_file():
        try:
            content = target_path.read_text(encoding="utf-8")
            import_re = re.compile(r"""(?:import\s+.*?\s+from\s+|require\()\s*['"](\.[^'"]+)['"]""")
            for imp_path in import_re.findall(content):
                resolved = _resolve_import_to_workspace_file(workspace_dir, target_norm, imp_path)
                if resolved and resolved != target_norm:
                    allowed.add(resolved)
        except Exception:
            pass

    if not allowed:
        return ""

    sig_prefixes = ("export ", "def ", "class ", "async def ", "pub fn ", "pub struct ", "func ")
    contracts = []
    for f in sorted(allowed):
        if not is_source_code_file(f) or is_sensitive_file(f):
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
    target_norm = normalize_rel(target_file)
    target_dir = (workspace_dir / target_norm).parent
    lines = []
    for f in get_all_workspace_files(workspace_dir):
        if f == target_norm or not f.endswith((".js", ".jsx", ".ts", ".tsx")):
            continue
        rel = os.path.relpath(workspace_dir / f, target_dir)
        rel_no_ext = re.sub(r"\.(js|jsx|ts|tsx)$", "", rel).replace("\\", "/")
        if not rel_no_ext.startswith("."):
            rel_no_ext = f"./{rel_no_ext}"
        lines.append(f"- To import `{f}` -> use `'{rel_no_ext}'`")
    return "\n".join(lines) if lines else "No local JS/TS modules available."


def resolve_real_workspace_path(workspace_dir: Path, candidate_path: str, is_existing_target: bool = True) -> str:
    clean = normalize_rel(candidate_path)
    if not clean:
        return ""
    if (workspace_dir / clean).exists() or not is_existing_target:
        return clean

    all_files = get_all_workspace_files(workspace_dir)
    cand_name = Path(clean).name.lower()
    cand_stem = Path(clean).stem.lower()

    same_name = [f for f in all_files if Path(f).name.lower() == cand_name]
    if len(same_name) == 1:
        return same_name[0]
    if len(same_name) > 1:
        return clean

    similar = [
        f for f in all_files
        if len(Path(f).stem) >= 4 and len(cand_stem) >= 4
        and (cand_stem in Path(f).stem.lower() or Path(f).stem.lower() in cand_stem)
    ]
    return similar[0] if len(similar) == 1 else clean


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
                resolve_real_workspace_path(workspace_dir, cf)
                for cf in item.get("context_files", [])
                if resolve_real_workspace_path(workspace_dir, cf)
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


def _atomic_write(target: Path, text: str):
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def restore_backups(workspace_dir: Path, backups: dict):
    for rel, original in backups.items():
        path = validate_path(workspace_dir, rel)
        if original is None:
            path.unlink(missing_ok=True)
        else:
            _atomic_write(path, original)


def extract_and_write_file_blocks(
    workspace_dir: Path,
    raw_text: str,
    append: bool = False,
    protected: set[str] | None = None,
    backups: dict | None = None,
) -> list[str]:
    pattern = re.compile(r"<<<FILE:\s*([^\n>]+?)>>>\s*\n(.*?)\n<<<END>>>", re.DOTALL)
    protected_norm = {normalize_rel(p) for p in (protected or ())}
    root = workspace_dir.resolve()
    written = []

    for match in pattern.finditer(raw_text):
        rel_path = normalize_rel(match.group(1).strip().strip("`\"'"))
        content = match.group(2).strip()
        content = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n", "", content)
        content = re.sub(r"\n```\s*$", "", content)
        try:
            target = validate_path(workspace_dir, rel_path)

            reason = ""
            if rel_path in protected_norm:
                reason = "the model only saw a truncated copy of the original file"
            elif REDACTION_PLACEHOLDER in content:
                reason = "the output contains a redacted-secret placeholder"
            elif is_sensitive_file(rel_path) and target.exists():
                reason = "it is an existing sensitive file"
            if reason:
                target = validate_path(workspace_dir, rel_path + ".proposed")
                console.print(f"[yellow]{escape(f'{rel_path}: not overwritten because {reason}. Saved as {rel_path}.proposed')}[/yellow]")

            target.parent.mkdir(parents=True, exist_ok=True)
            rel_key = target.relative_to(root).as_posix()
            existing = target.read_text(encoding="utf-8") if target.exists() else None
            if backups is not None:
                backups.setdefault(rel_key, existing)

            if append and existing is not None:
                _atomic_write(target, f"{existing}\n\n{content}")
            else:
                _atomic_write(target, content)
            written.append(rel_key)
        except Exception as e:
            console.print(f"[red]{escape(f'File write error ({rel_path}): {e}')}[/red]")
    return written


_IMPORT_RE = re.compile(r"""(?:import\s+[\s\S]*?\s+from\s+|import\s+|require\()\s*['"](\.[^'"]+)['"]""")
_JSX_RE = re.compile(r"</?[A-Za-z][\w.]*[\s/>]|<>|</>")
_TS_RE = re.compile(
    r"(?:^\s*(?:export\s+)?(?:interface\s+\w+|type\s+\w+\s*=)"
    r"|\b(?:const|let|var)\s+\w+\s*:\s*[A-Za-z_][\w<>\[\]|. ]*\s*="
    r"|\(\s*\w+\s*:\s*(?:string|number|boolean|any|void|unknown)\b"
    r"|\)\s*:\s*(?:string|number|boolean|void|any|Promise<)(?=[\s=;{,)])"
    r")",
    re.MULTILINE,
)
_ASSET_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ttf", ".otf", ".mp3", ".mp4")
_IMPORT_EXTS = ("", ".js", ".jsx", ".ts", ".tsx", "/index.js", "/index.jsx", "/index.ts", "/index.tsx")


def _node_syntax_error(text: str) -> str:
    node = shutil.which("node")
    if not node:
        return ""
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "check.mjs"
        probe.write_text(text, encoding="utf-8")
        try:
            res = subprocess.run([node, "--check", str(probe)], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        except Exception:
            return ""
    if res.returncode == 0:
        return ""
    lines = [ln.strip() for ln in (res.stderr or "").splitlines() if ln.strip()][:4]
    return " | ".join(lines)


def verify_written_code(workspace_dir: Path, written_files: list[str]) -> list[str]:
    errors = []

    for rel_file in written_files:
        file_path = workspace_dir / rel_file
        if not file_path.is_file():
            continue
        suffix = file_path.suffix.lower()
        if suffix not in (".json", ".py", ".js", ".jsx", ".ts", ".tsx"):
            continue
        try:
            text = file_path.read_text(encoding="utf-8")
        except Exception as e:
            errors.append(f"{rel_file}: cannot be read as UTF-8 text ({e})")
            continue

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

        for imp_path in sorted(set(_IMPORT_RE.findall(text))):
            if imp_path.lower().endswith(_ASSET_EXTS):
                continue
            resolved_base = (file_path.parent / imp_path).resolve()
            if not any(Path(str(resolved_base) + ext).exists() for ext in _IMPORT_EXTS):
                errors.append(f"{rel_file}: Import path '{imp_path}' does not exist on disk!")

        if suffix in (".js", ".jsx") and _TS_RE.search(text):
            errors.append(f"{rel_file}: TypeScript syntax detected inside a {suffix} file!")

        if suffix == ".js" and not _JSX_RE.search(text):
            node_error = _node_syntax_error(text)
            if node_error:
                errors.append(f"{rel_file}: Node syntax check failed -> {node_error}")

    return errors


def get_workspace_snapshot(workspace_dir: Path, max_chars: int = 8000) -> str:
    ignored_files = {"package-lock.json", "yarn.lock", "DEVELOPMENT_LOG.md", ".Rhistory"}
    priority_names = {"ACTION_PLAN.md", "app.json", "app.config.js", "package.json", "App.js"}
    files = sorted(
        [
            p for p in workspace_dir.rglob("*")
            if p.is_file() and not _is_ignored(workspace_dir, p) and p.name not in ignored_files
        ],
        key=lambda p: (0 if p.name in priority_names else 1, str(p))
    )
    if not files:
        return "Workspace is currently empty."
    snapshot, total = [], 0
    for f in files:
        rel = f.relative_to(workspace_dir).as_posix()
        if is_sensitive_file(rel):
            snapshot.append(f"--- FILE: {rel} (sensitive, content hidden) ---")
            continue
        try:
            text, _ = read_context_file(f, 1500)
            block = f"--- FILE: {rel} ---\n{text}\n"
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
    asset_pattern = re.compile(r"['\"`]((?:\.{1,2}/)*(?:assets|images|img)/[^'\"`\s]+\.(?:png|jpg|jpeg|webp))['\"`]", re.IGNORECASE)
    root = workspace_dir.resolve()
    referenced = set()
    for f in workspace_dir.rglob("*"):
        if f.is_file() and f.suffix.lower() in text_exts and not _is_ignored(workspace_dir, f):
            try:
                content = f.read_text(encoding="utf-8")
            except Exception:
                continue
            for match in asset_pattern.findall(content):
                if match.startswith("."):
                    try:
                        referenced.add((f.parent.resolve() / match).resolve().relative_to(root).as_posix())
                    except ValueError:
                        continue
                else:
                    referenced.add(normalize_rel(match))
    return sorted([rel for rel in referenced if not (workspace_dir / rel).exists()])


def _scrubbed_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k in SAFE_ENV_KEYS}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def execute_python_script(workspace_dir: Path, relative_path: str, timeout: int = 30) -> str:
    try:
        target = validate_path(workspace_dir, relative_path)
    except PermissionError as e:
        return f"Error: {e}"
    if not target.is_file():
        return f"Error: {relative_path} not found."
    try:
        result = subprocess.run(
            [sys.executable, str(target)],
            cwd=str(workspace_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env=_scrubbed_env(),
        )
    except subprocess.TimeoutExpired:
        return f"TIMEOUT: {relative_path} did not finish within {timeout}s and was stopped."
    except Exception as e:
        return f"Error: could not run {relative_path}: {e}"
    return f"EXIT CODE: {result.returncode}\nSTDOUT:\n{result.stdout[:4000]}\nSTDERR:\n{result.stderr[:4000]}"


def git_available() -> bool:
    return shutil.which("git") is not None and os.getenv("ARCH_NO_GIT") != "1"


def _git(workspace_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.name=Arch Studio", "-c", "user.email=arch-studio@localhost", "-c", "commit.gpgsign=false", *args],
        cwd=str(workspace_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def git_snapshot(workspace_dir: Path, message: str, allow_empty: bool = False) -> tuple[bool, str]:
    if not git_available():
        return False, "git unavailable or disabled; no snapshot taken"
    try:
        if not (workspace_dir / ".git").exists():
            init = _git(workspace_dir, "init")
            if init.returncode != 0:
                return False, f"git init failed: {init.stderr.strip()}"
            ignore_file = workspace_dir / ".gitignore"
            if not ignore_file.exists():
                ignore_file.write_text(DEFAULT_WORKSPACE_GITIGNORE, encoding="utf-8")
        _git(workspace_dir, "add", "-A")
        args = ["commit", "-m", message]
        if allow_empty:
            args.append("--allow-empty")
        commit = _git(workspace_dir, *args)
        if commit.returncode != 0:
            if "nothing to commit" in (commit.stdout + commit.stderr).lower():
                return False, "no changes to snapshot"
            return False, f"git commit failed: {(commit.stderr or commit.stdout).strip()}"
        head = _git(workspace_dir, "rev-parse", "--short", "HEAD")
        return True, head.stdout.strip() or "committed"
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, f"git snapshot failed: {e}"
