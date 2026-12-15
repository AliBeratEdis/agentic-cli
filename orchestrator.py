import os
import re
import sys
import json
import time
from pathlib import Path
import questionary
from crewai import Agent, Task, Crew, Process
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from config import BASE_DIR, console, ask_with_resume, confirm_exit
from i18n import t
from workspace_utils import (
    clean_model_reply,
    get_workspace_snapshot,
    get_file_tree,
    find_missing_visual_assets,
    extract_and_write_file_blocks,
    verify_written_code,
    execute_python_script,
    build_relative_import_cheatsheet,
    build_export_contracts,
    is_source_code_file,
    log_agent_trace,
    normalize_rel,
    validate_path,
    read_context_file,
    restore_backups,
    git_snapshot,
)
from visual_generator import generate_image_asset
from llm_factory import CallBudget, BudgetExceeded

MAX_TARGET_CONTEXT_CHARS = 12000
MAX_CONTEXT_FILE_CHARS = 4000


def load_prompt_file(filename: str) -> str:
    path = BASE_DIR / "prompts" / filename
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def parse_hierarchical_plan(raw_output: str) -> dict:
    cleaned = clean_model_reply(raw_output)
    cleaned = re.sub(r"```(?:json)?\s*|\s*```", "", cleaned).strip()
    cleaned = re.sub(r'\}\s*,\s*"\s*\{', '}, {', cleaned)
    cleaned = re.sub(r",\s*([\]\}])", r"\1", cleaned)

    decoder = json.JSONDecoder()
    candidates = []
    for idx, ch in enumerate(cleaned):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(cleaned[idx:])
                if isinstance(obj, dict) and ("domains" in obj or "code_architecture" in obj):
                    candidates.append(obj)
            except Exception:
                continue

    if not candidates:
        raise ValueError("Architect did not return valid JSON.")

    with_domains = [c for c in candidates if "domains" in c]
    data = with_domains[-1] if with_domains else candidates[-1]
    if "domains" not in data:
        data = {
            "project_grand_goal": data.get("project_grand_goal", "Build requested project"),
            "domains": {
                "visual_assets": data.get("visual_assets", []),
                "code_architecture": data.get("code_architecture", []),
                "documentation_and_other": data.get("documentation_and_other", [])
            }
        }
    return data


def _resolve_dependency_files(depends_on: list, task_outputs: dict | None) -> list[str]:
    files: list[str] = []
    for dep in (depends_on or []):
        if task_outputs and dep in task_outputs:
            files.extend(task_outputs[dep])
        else:
            files.append(normalize_rel(str(dep)))
    return list(dict.fromkeys(files))


def _build_step_context(
    workspace_dir: Path,
    task: dict,
    target_file: str,
    part: int,
    depends_on: list,
    completed_files: dict,
    task_outputs: dict | None = None,
) -> tuple[str, bool]:
    is_code_target = is_source_code_file(target_file)
    target_norm = normalize_rel(target_file)
    target_truncated = False
    dep_files = _resolve_dependency_files(depends_on, task_outputs)
    context_blocks = [f"[Exact Project File Tree]:\n{get_file_tree(workspace_dir)}"]

    if is_code_target:
        relevant_files = list(task.get("context_files", [])) + dep_files
        exports_info = build_export_contracts(workspace_dir, target_file, relevant_files=relevant_files)

        if exports_info:
            context_blocks.insert(0, f"[RELEVANT MODULE SIGNATURES FOR {target_file} (Match exact names and signatures)]:\n{exports_info}")

        if target_file.endswith((".js", ".jsx", ".ts", ".tsx")):
            cheatsheet = build_relative_import_cheatsheet(workspace_dir, target_file)
            context_blocks.insert(0, f"[MANDATORY EXACT IMPORT PATHS FOR {target_file}]:\n{cheatsheet}")

    for rel_path in task.get("context_files", []):
        try:
            p = validate_path(workspace_dir, rel_path)
        except PermissionError:
            continue
        if p.exists() and p.is_file():
            try:
                text, _ = read_context_file(p, MAX_CONTEXT_FILE_CHARS)
                context_blocks.append(f"--- CONTEXT FILE: {rel_path} ---\n{text}")
            except Exception:
                pass

    if part == 1:
        try:
            target_path = validate_path(workspace_dir, target_file)
        except PermissionError:
            target_path = None
        if target_path is not None and target_path.exists() and target_path.is_file():
            try:
                text, target_truncated = read_context_file(target_path, MAX_TARGET_CONTEXT_CHARS)
                context_blocks.append(f"--- CURRENT TARGET FILE ON DISK ({target_file}) ---\n{text}")
            except Exception:
                pass

    if part > 1 and target_norm in completed_files:
        context_blocks.append(f"--- PREVIOUS CHUNK OF {target_file} ---\n{completed_files[target_norm][-3000:]}")

    for dep_key in dep_files:
        if dep_key in completed_files and dep_key != target_norm:
            context_blocks.append(f"--- COMPLETED DEPENDENCY ({dep_key}) ---\n{completed_files[dep_key][:2500]}")

    return "\n\n".join(context_blocks), target_truncated


def _run_code_with_self_heal(
    specialist: Agent,
    workspace_dir: Path,
    target_file: str,
    base_description: str,
    append: bool,
    protected: set[str] | None = None,
    budget: CallBudget | None = None,
) -> tuple[list[str], float]:
    total_time = 0.0
    current_desc = base_description
    written = []
    backups: dict = {}

    for attempt in range(1, 4):
        if attempt > 1 and backups:
            restore_backups(workspace_dir, backups)

        if budget is not None:
            budget.charge("CODE")

        step_task = Task(description=current_desc, expected_output=f"Completed artifact for {target_file}.", agent=specialist)
        t0 = time.perf_counter()
        step_output = str(Crew(agents=[specialist], tasks=[step_task], process=Process.sequential, tracing=False, verbose=True).kickoff())
        attempt_elapsed = time.perf_counter() - t0
        total_time += attempt_elapsed

        written = extract_and_write_file_blocks(workspace_dir, step_output, append=append, protected=protected, backups=backups)
        log_agent_trace(workspace_dir, f"02_code_attempt_{attempt}", Path(target_file).stem, current_desc, step_output, "\n".join(written), attempt_elapsed)

        if not written:
            current_desc = (
                f"{base_description}\n\n[CRITICAL FORMAT ERROR ON ATTEMPT {attempt}]: "
                f"You failed to output `<<<FILE: {target_file}>>> ... <<<END>>>`. Output the complete file now."
            )
            continue

        code_errors = verify_written_code(workspace_dir, written)
        if not code_errors:
            return written, total_time

        error_report = "\n".join(f"- {err}" for err in code_errors)
        console.print(f"[yellow]{escape(f'[Self-Heal Attempt {attempt}/3] Fixing errors in {target_file}:')}\n{escape(error_report)}[/yellow]")
        current_desc = (
            f"{base_description}\n\n[AUTOMATED VERIFICATION FAILED ON ATTEMPT {attempt}]:\n{error_report}\n"
            "Fix every error above using the exact relative paths and pure JavaScript syntax."
        )

    return written, total_time


def _plan_with_retries(architect_agent: Agent, workspace_dir: Path, base_prompt: str, max_attempts: int = 3) -> dict | None:
    current_prompt = base_prompt
    for attempt in range(1, max_attempts + 1):
        plan_task = Task(description=current_prompt, expected_output="Raw valid JSON hierarchical plan.", agent=architect_agent)
        while True:
            try:
                t_plan = time.perf_counter()
                raw_plan = str(Crew(agents=[architect_agent], tasks=[plan_task], tracing=False, verbose=True).kickoff())
                plan_elapsed = time.perf_counter() - t_plan
                break
            except KeyboardInterrupt:
                console.print(f"\n[yellow]{t('interrupted_plan')}[/yellow]")
                if confirm_exit(t):
                    sys.exit(0)

        log_agent_trace(workspace_dir, f"01_planning_attempt_{attempt}", "ARCHITECT", current_prompt, raw_plan, clean_model_reply(raw_plan), plan_elapsed)
        try:
            return parse_hierarchical_plan(raw_plan)
        except Exception as e:
            console.print(f"[yellow]{escape(f'[Architect attempt {attempt}/{max_attempts}] invalid plan ({e}); retrying...')}[/yellow]")
            current_prompt = (
                f"{base_prompt}\n\n[YOUR PREVIOUS ANSWER WAS REJECTED ON ATTEMPT {attempt}]: {e}\n"
                "Return ONLY one raw valid JSON object matching the exact schema: no markdown fences, no commentary, no trailing commas."
            )
    return None


def _scripts_allowed(current: bool | None) -> bool:
    if current is not None:
        return current
    return bool(ask_with_resume(lambda: questionary.confirm(t("confirm_run_scripts"), default=False).ask(), t))


def _run_specialists(workspace_dir: Path, mode: str, plan_data: dict, grand_goal: str, exclusions: str, code_agent: Agent, doc_agent: Agent, budget: CallBudget | None = None):
    domains = plan_data.get("domains", {})
    completed_files: dict[str, str] = {}
    task_outputs: dict[str, list[str]] = {}
    run_scripts = {"1": True, "0": False}.get(os.getenv("ARCH_RUN_SCRIPTS", ""))

    for vis_task in domains.get("visual_assets", []):
        target_file = vis_task.get("target_file", "assets/output.png")
        prompt_desc = f"{vis_task.get('purpose', '')}. {vis_task.get('scope_and_limits', '')}"
        t0 = time.perf_counter()
        result_msg = generate_image_asset(workspace_dir=workspace_dir, relative_path=target_file, prompt=prompt_desc, mode=mode)
        console.print(f"[green]{escape(f'[Visual] {result_msg} ({time.perf_counter() - t0:.2f}s)')}[/green]")

    for domain_key, specialist in [("code_architecture", code_agent), ("documentation_and_other", doc_agent)]:
        for task in domains.get(domain_key, []):
            target_file = task.get("target_file", "output.txt")
            chunk = task.get("chunk_info", {})
            part = chunk.get("part", 1)
            total_parts = chunk.get("total_parts", 1)
            depends_on = chunk.get("depends_on", [])

            context_str, target_truncated = _build_step_context(workspace_dir, task, target_file, part, depends_on, completed_files, task_outputs)
            protected = {normalize_rel(target_file)} if target_truncated else set()
            if protected:
                console.print(
                    f"[yellow]{escape(f'{target_file} is larger than the {MAX_TARGET_CONTEXT_CHARS} characters shown to the model; its output will be saved as {target_file}.proposed instead of overwriting it.')}[/yellow]"
                )

            task_desc = (
                f"PROJECT GOAL: {grand_goal}\nSTRICT EXCLUSIONS: {exclusions}\n"
                f"TASK ({task.get('task_id')} - Part {part}/{total_parts}): {task.get('purpose')}\n"
                f"TARGET FILE: {target_file}\nCONSTRAINTS: {task.get('scope_and_limits')}\n\n"
                f"{context_str}\n\nOutput ONLY the file block:\n<<<FILE: {target_file}>>>\n...code or text...\n<<<END>>>"
            )

            if domain_key == "code_architecture":
                written, step_elapsed = _run_code_with_self_heal(specialist, workspace_dir, target_file, task_desc, append=(part > 1), protected=protected, budget=budget)
            else:
                if budget is not None:
                    budget.charge("DOC")
                step_task = Task(description=task_desc, expected_output=f"Completed {target_file}", agent=specialist)
                t0 = time.perf_counter()
                step_output = str(Crew(agents=[specialist], tasks=[step_task], process=Process.sequential, tracing=False, verbose=True).kickoff())
                step_elapsed = time.perf_counter() - t0
                written = extract_and_write_file_blocks(workspace_dir, step_output, append=(part > 1), protected=protected)
                log_agent_trace(workspace_dir, "03_docs", Path(target_file).stem, task_desc, step_output, "\n".join(written), step_elapsed)

            task_id = task.get("task_id", "")
            if task_id and written:
                task_outputs.setdefault(task_id, []).extend(w for w in written if w not in task_outputs.get(task_id, []))

            for wf in written:
                p = workspace_dir / wf
                if p.exists():
                    completed_files[wf] = p.read_text(encoding="utf-8")
                if wf.endswith(".py") and part == total_parts:
                    run_scripts = _scripts_allowed(run_scripts)
                    if run_scripts:
                        exec_out = execute_python_script(workspace_dir, wf)
                        console.print(f"[dim]{escape(f'Execution Test ({wf}):')}\n{escape(exec_out[:500])}[/dim]")

            summary = f"[{domain_key}] {task.get('task_id')} -> {', '.join(written) or target_file} ({step_elapsed:.2f}s)"
            console.print(f"[green]{escape(summary)}[/green]")

    for asset_path in find_missing_visual_assets(workspace_dir):
        t0 = time.perf_counter()
        result_msg = generate_image_asset(
            workspace_dir=workspace_dir,
            relative_path=asset_path,
            prompt=f"Asset referenced by the generated code for: {grand_goal}. File: {asset_path}",
            mode=mode,
        )
        console.print(f"[green]{escape(f'[Post-code visual] {result_msg} ({time.perf_counter() - t0:.2f}s)')}[/green]")


def _print_snapshot_result(label: str, committed: bool, info: str):
    console.print(f"[dim]{escape(f'{label}: {info}')}[/dim]")


def execute_pipeline(llms: dict, workspace_dir: Path, mode: str, structured_prd: dict, is_revision: bool = False):
    architect_rules = load_prompt_file(".architectPrompt.txt")
    code_rules = load_prompt_file(".codePrompt.txt")
    doc_rules = load_prompt_file(".docPrompt.txt")

    grand_goal = structured_prd.get("goal", "Execute requested changes")
    exclusions = structured_prd.get("exclusions", "None")
    is_small_fix = structured_prd.get("is_small_fix", False)
    budget = CallBudget(mode)

    if is_small_fix:
        console.print("[bold green]Fast-Track Active: Small verified revision detected; routing directly to Coding Specialist.[/bold green]")
        plan_data = {
            "project_grand_goal": grand_goal,
            "domains": {
                "visual_assets": [],
                "code_architecture": [
                    {
                        "task_id": f"FIX-{idx+1:02d}",
                        "purpose": f"{chg['exact_instruction']} (Root cause: {chg['root_cause']})",
                        "target_file": chg["target_file"],
                        "context_files": chg["context_files"],
                        "scope_and_limits": "Modify existing file cleanly; preserve existing exports and imports.",
                        "chunk_info": {"part": 1, "total_parts": 1, "depends_on": []}
                    }
                    for idx, chg in enumerate(structured_prd.get("verified_changes", []))
                ],
                "documentation_and_other": []
            }
        }
        note = budget.describe_worst_case(plan_data)
        if note:
            console.print(f"[dim]{escape(note)}[/dim]")
    else:
        architect_agent = Agent(
            role="Capacity-Aware System Architect",
            goal="Decompose project into strict JSON tasks matching model capacity limits.",
            backstory=architect_rules,
            llm=llms["ARCHITECT"],
            verbose=False,
            allow_delegation=False
        )
        file_tree = get_file_tree(workspace_dir)
        snapshot = get_workspace_snapshot(workspace_dir)
        missing_assets = find_missing_visual_assets(workspace_dir)
        missing_str = "\n".join(f"- {m}" for m in missing_assets) if missing_assets else "None"

        plan_prompt = (
            f"Exact Project File Tree:\n{file_tree}\n\n"
            f"Workspace Snapshot:\n{snapshot}\n\n"
            f"Missing Visual Assets on Disk:\n{missing_str}\n\n"
            f"Verified Specification JSON:\n{structured_prd.get('raw_prd', '')}"
        )
        plan_data = _plan_with_retries(architect_agent, workspace_dir, plan_prompt)
        if plan_data is not None:
            grand_goal = plan_data.get("project_grand_goal", grand_goal)
        else:
            console.print("[red]Architect did not return a valid plan after 3 attempts; switching to fallback task.[/red]")
            plan_data = {
                "project_grand_goal": grand_goal,
                "domains": {
                    "visual_assets": [],
                    "code_architecture": [{
                        "task_id": "CODE-01",
                        "purpose": grand_goal,
                        "target_file": "main.py",
                        "context_files": [],
                        "scope_and_limits": "Max 180 lines.",
                        "chunk_info": {"part": 1, "total_parts": 1, "depends_on": []}
                    }],
                    "documentation_and_other": []
                }
            }

        domains = plan_data.get("domains", {})
        table = Table(title=f"Execution Plan | Goal: {escape(str(grand_goal))}")
        table.add_column("Domain", style="cyan")
        table.add_column("ID", style="magenta")
        table.add_column("Target File", style="green")
        table.add_column("Purpose", style="white")
        for domain_key in ["visual_assets", "code_architecture", "documentation_and_other"]:
            for task in domains.get(domain_key, []):
                table.add_row(
                    escape(domain_key),
                    escape(str(task.get("task_id", "-"))),
                    escape(str(task.get("target_file", "-"))),
                    escape(str(task.get("purpose", "-"))),
                )
        table.caption = budget.describe_worst_case(plan_data) or None
        console.print(table)

        proceed = ask_with_resume(lambda: questionary.confirm(t("confirm_exec"), default=True).ask(), t)
        if not proceed:
            return

    code_agent = Agent(role="Senior Software Engineer", goal="Write clean, complete code without syntax or import errors.", backstory=code_rules, llm=llms["CODE"], verbose=False, allow_delegation=False)
    doc_agent = Agent(role="Technical Documentation Specialist", goal="Write concise, accurate documentation.", backstory=doc_rules, llm=llms["DOC"], verbose=False, allow_delegation=False)

    committed, info = git_snapshot(workspace_dir, "Arch Studio: snapshot before run", allow_empty=True)
    _print_snapshot_result("Safety snapshot", committed, info)

    try:
        _run_specialists(workspace_dir, mode, plan_data, grand_goal, exclusions, code_agent, doc_agent, budget)
    except BudgetExceeded as e:
        console.print(f"[bold red]{escape(str(e))}[/bold red]")
    finally:
        done, done_info = git_snapshot(workspace_dir, f"Arch Studio: {str(grand_goal)[:72]}")
        if done:
            console.print(
                f"[bold green]{escape(f'Changes committed ({done_info}).')}[/bold green] "
                f"[dim]{escape(f'Review: git -C \"{workspace_dir}\" show --stat HEAD   |   Undo this run: git -C \"{workspace_dir}\" reset --hard HEAD~1')}[/dim]"
            )
        elif committed:
            _print_snapshot_result("Post-run snapshot", done, done_info)
