import re
import sys
import json
import time
from pathlib import Path
import questionary
from crewai import Agent, Task, Crew, Process
from rich.panel import Panel
from rich.table import Table
from rich.markup import escape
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
    create_workspace_git_snapshot,
)
from visual_generator import generate_image_asset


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

    data = candidates[-1]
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


def _build_step_context(
    workspace_dir: Path,
    task: dict,
    target_file: str,
    part: int,
    depends_on: list,
    completed_files: dict,
    task_outputs: dict,
) -> tuple[str, bool]:
    """Bağlam metnini ve hedef dosyanın kırpılıp kırpılmadığı (is_truncated) bilgisini döner."""
    clean_target = normalize_rel(target_file)
    is_code_target = is_source_code_file(clean_target)
    context_blocks = [f"[Exact Project File Tree]:\n{get_file_tree(workspace_dir)}"]
    is_truncated = False

    # Bağımlı görevlerin ürettiği gerçek dosya yollarını çözümle
    dep_files = []
    for dep in (depends_on or []):
        if dep in task_outputs:
            dep_files.extend(task_outputs[dep])
        else:
            dep_files.append(normalize_rel(dep))

    if is_code_target:
        relevant_files = [normalize_rel(f) for f in task.get("context_files", [])] + dep_files
        exports_info = build_export_contracts(workspace_dir, clean_target, relevant_files=relevant_files)

        if exports_info:
            context_blocks.insert(0, f"[RELEVANT MODULE SIGNATURES FOR {clean_target} (Match exact names and signatures)]:\n{exports_info}")

        if clean_target.endswith((".js", ".jsx", ".ts", ".tsx")):
            cheatsheet = build_relative_import_cheatsheet(workspace_dir, clean_target)
            context_blocks.insert(0, f"[MANDATORY EXACT IMPORT PATHS FOR {clean_target}]:\n{cheatsheet}")

    for rel_path in task.get("context_files", []):
        clean_cf = normalize_rel(rel_path)
        try:
            p = validate_path(workspace_dir, clean_cf)
            if p.exists() and p.is_file():
                context_blocks.append(f"--- CONTEXT FILE: {clean_cf} ---\n{p.read_text(encoding='utf-8')[:4000]}")
        except Exception:
            pass

    try:
        target_path = validate_path(workspace_dir, clean_target)
        if part == 1 and target_path.exists():
            full_text = target_path.read_text(encoding="utf-8")
            max_target_chars = 12000
            if len(full_text) > max_target_chars:
                is_truncated = True
                context_blocks.append(
                    f"--- CURRENT TARGET FILE ON DISK ({clean_target}) [TRUNCATED - {len(full_text)} chars total] ---\n"
                    f"{full_text[:max_target_chars]}"
                )
            else:
                context_blocks.append(f"--- CURRENT TARGET FILE ON DISK ({clean_target}) ---\n{full_text}")
    except Exception:
        pass

    if part > 1 and clean_target in completed_files:
        context_blocks.append(f"--- PREVIOUS CHUNK OF {clean_target} ---\n{completed_files[clean_target][-3000:]}")

    for df in dict.fromkeys(dep_files):
        if df in completed_files and df != clean_target:
            context_blocks.append(f"--- COMPLETED DEPENDENCY ({df}) ---\n{completed_files[df][:2500]}")

    return "\n\n".join(context_blocks), is_truncated


def _run_code_with_self_heal(
    specialist: Agent,
    workspace_dir: Path,
    target_file: str,
    base_description: str,
    append: bool,
    is_truncated: bool = False,
) -> tuple[list[str], float]:
    total_time = 0.0
    current_desc = base_description
    written = []
    clean_target = normalize_rel(target_file)

    # Kırpılmış büyük dosyaların üzerine yazılarak veri kaybedilmesini önle
    if is_truncated and not append:
        console.print(
            f"[bold yellow][Safety Guard] '{escape(clean_target)}' exceeds 12,000 chars and was truncated in context. "
            "Skipping overwrite to prevent silent tail deletion.[/bold yellow]"
        )
        return [], 0.0

    # Self-heal tekrarlarında chunk birikmesini önlemek için başlangıç yedeği al
    target_path = validate_path(workspace_dir, clean_target)
    had_original = target_path.exists()
    original_content = target_path.read_text(encoding="utf-8") if had_original else None

    for attempt in range(1, 4):
        # Her denemeden önce dosyayı başlangıç durumuna döndür
        if attempt > 1:
            if had_original and original_content is not None:
                target_path.write_text(original_content, encoding="utf-8")
            elif target_path.exists():
                target_path.unlink()

        step_task = Task(description=current_desc, expected_output=f"Completed artifact for {clean_target}.", agent=specialist)
        t0 = time.perf_counter()
        step_output = str(Crew(agents=[specialist], tasks=[step_task], process=Process.sequential, tracing=False, verbose=True).kickoff())
        attempt_elapsed = time.perf_counter() - t0
        total_time += attempt_elapsed

        written = extract_and_write_file_blocks(workspace_dir, step_output, append=append)
        log_agent_trace(workspace_dir, f"02_code_attempt_{attempt}", Path(clean_target).stem, current_desc, step_output, "\n".join(written), attempt_elapsed)

        if not written:
            current_desc = (
                f"{base_description}\n\n[CRITICAL FORMAT ERROR ON ATTEMPT {attempt}]: "
                f"You failed to output `<<<FILE: {clean_target}>>> ... <<<END>>>`. Output the complete file now."
            )
            continue

        code_errors = verify_written_code(workspace_dir, written)
        if not code_errors:
            return written, total_time

        error_report = "\n".join(f"- {err}" for err in code_errors)
        console.print(f"[yellow][Self-Heal Attempt {attempt}/3] Fixing errors in {escape(clean_target)}:\n{escape(error_report)}[/yellow]")
        current_desc = (
            f"{base_description}\n\n[AUTOMATED VERIFICATION FAILED ON ATTEMPT {attempt}]:\n{error_report}\n"
            "Fix every error above using the exact relative paths and valid syntax."
        )

    return written, total_time


def execute_pipeline(llms: dict, workspace_dir: Path, mode: str, structured_prd: dict, is_revision: bool = False):
    architect_rules = load_prompt_file(".architectPrompt.txt")
    code_rules = load_prompt_file(".codePrompt.txt")
    doc_rules = load_prompt_file(".docPrompt.txt")

    if create_workspace_git_snapshot(workspace_dir, f"snapshot before: {grand_goal[:60]}"):
        console.print("[dim][Git] Workspace snapshot saved (use `git diff` or `git checkout .` to revert).[/dim]")

    grand_goal = structured_prd.get("goal", "Execute requested changes")
    exclusions = structured_prd.get("exclusions", "None")
    is_small_fix = structured_prd.get("is_small_fix", False)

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

        base_plan_prompt = (
            f"Exact Project File Tree:\n{file_tree}\n\n"
            f"Workspace Snapshot:\n{snapshot}\n\n"
            f"Missing Visual Assets on Disk:\n{missing_str}\n\n"
            f"Verified Specification JSON:\n{structured_prd.get('raw_prd', '')}"
        )

        plan_data = None
        current_plan_prompt = base_plan_prompt

        for plan_attempt in range(1, 4):
            plan_task = Task(description=current_plan_prompt, expected_output="Raw valid JSON hierarchical plan.", agent=architect_agent)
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

            log_agent_trace(workspace_dir, f"01_planning_attempt_{plan_attempt}", "ARCHITECT", current_plan_prompt, raw_plan, clean_model_reply(raw_plan), plan_elapsed)

            try:
                plan_data = parse_hierarchical_plan(raw_plan)
                grand_goal = plan_data.get("project_grand_goal", grand_goal)
                break
            except Exception as e:
                console.print(f"[yellow][Architect Attempt {plan_attempt}/3] JSON parse failed ({escape(str(e))}); retrying...[/yellow]")
                current_plan_prompt = (
                    f"{base_plan_prompt}\n\n[JSON PARSE ERROR ON ATTEMPT {plan_attempt}]: {e}\n"
                    "Return ONLY valid, raw JSON matching the exact schema with no markdown fences or trailing commas."
                )

        if plan_data is None:
            console.print("[red]Architect JSON failed after 3 attempts; switching to fallback task.[/red]")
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
        table = Table(title=f"Execution Plan | Goal: {grand_goal}")
        table.add_column("Domain", style="cyan")
        table.add_column("ID", style="magenta")
        table.add_column("Target File", style="green")
        table.add_column("Purpose", style="white")
        for domain_key in ["visual_assets", "code_architecture", "documentation_and_other"]:
            for task in domains.get(domain_key, []):
                table.add_row(domain_key, task.get("task_id", "-"), task.get("target_file", "-"), task.get("purpose", "-"))
        console.print(table)

        proceed = ask_with_resume(lambda: questionary.confirm(t("confirm_exec"), default=True).ask(), t)
        if not proceed:
            return

    code_agent = Agent(role="Senior Software Engineer", goal="Write clean, complete code without syntax or import errors.", backstory=code_rules, llm=llms["CODE"], verbose=False, allow_delegation=False)
    doc_agent = Agent(role="Technical Documentation Specialist", goal="Write concise, accurate documentation.", backstory=doc_rules, llm=llms["DOC"], verbose=False, allow_delegation=False)

    domains = plan_data.get("domains", {})
    completed_files = {}
    task_outputs = {}

    for vis_task in domains.get("visual_assets", []):
        target_file = vis_task.get("target_file", "assets/output.png")
        prompt_desc = f"{vis_task.get('purpose', '')}. {vis_task.get('scope_and_limits', '')}"
        t0 = time.perf_counter()
        result_msg = generate_image_asset(workspace_dir=workspace_dir, relative_path=target_file, prompt=prompt_desc, mode=mode)
        console.print(f"[green][Visual] {escape(str(result_msg))} ({time.perf_counter() - t0:.2f}s)[/green]")

    for domain_key, specialist in [("code_architecture", code_agent), ("documentation_and_other", doc_agent)]:
        for task in domains.get(domain_key, []):
            task_id = task.get("task_id", "")
            target_file = task.get("target_file", "output.txt")
            chunk = task.get("chunk_info", {})
            part = chunk.get("part", 1)
            total_parts = chunk.get("total_parts", 1)
            depends_on = chunk.get("depends_on", [])

            context_str, is_truncated = _build_step_context(
                workspace_dir, task, target_file, part, depends_on, completed_files, task_outputs
            )
            task_desc = (
                f"PROJECT GOAL: {grand_goal}\nSTRICT EXCLUSIONS: {exclusions}\n"
                f"TASK ({task_id} - Part {part}/{total_parts}): {task.get('purpose')}\n"
                f"TARGET FILE: {target_file}\nCONSTRAINTS: {task.get('scope_and_limits')}\n\n"
                f"{context_str}\n\nOutput ONLY the file block:\n<<<FILE: {target_file}>>>\n...code or text...\n<<<END>>>"
            )

            if domain_key == "code_architecture":
                written, step_elapsed = _run_code_with_self_heal(
                    specialist, workspace_dir, target_file, task_desc, append=(part > 1), is_truncated=is_truncated
                )
            else:
                step_task = Task(description=task_desc, expected_output=f"Completed {target_file}", agent=specialist)
                t0 = time.perf_counter()
                step_output = str(Crew(agents=[specialist], tasks=[step_task], process=Process.sequential, tracing=False, verbose=True).kickoff())
                step_elapsed = time.perf_counter() - t0
                written = extract_and_write_file_blocks(workspace_dir, step_output, append=(part > 1))
                log_agent_trace(workspace_dir, "03_docs", Path(target_file).stem, task_desc, step_output, "\n".join(written), step_elapsed)

            if task_id and written:
                task_outputs.setdefault(task_id, []).extend(written)

            for wf in written:
                norm_wf = normalize_rel(wf)
                p = workspace_dir / norm_wf
                if p.exists():
                    completed_files[norm_wf] = p.read_text(encoding="utf-8")
                if norm_wf.endswith(".py") and part == total_parts:
                    ok, exec_out = execute_python_script(p, workspace_dir)
                    status_lbl = "OK" if ok else "WARN"
                    console.print(f"[dim]Execution Test ({escape(norm_wf)}) [{status_lbl}]:\n{escape(exec_out[:500])}[/dim]")

            console.print(f"[green][{domain_key}] {escape(task_id)} -> {escape(', '.join(written) or target_file)} ({step_elapsed:.2f}s)[/green]")

    # Kod üretimi tamamlandıktan sonra yeni kodların referans verdiği eksik görselleri tekrar tara
    post_missing_assets = find_missing_visual_assets(workspace_dir)
    for asset_path in post_missing_assets:
        t0 = time.perf_counter()
        result_msg = generate_image_asset(
            workspace_dir=workspace_dir,
            relative_path=asset_path,
            prompt=f"Asset referenced by generated code for {grand_goal}: {asset_path}",
            mode=mode,
        )
        console.print(f"[green][Post-Code Visual] {escape(str(result_msg))} ({time.perf_counter() - t0:.2f}s)[/green]")
