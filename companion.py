import time
from pathlib import Path
import questionary
from rich.panel import Panel
from rich.markdown import Markdown
from rich.markup import escape
from config import BASE_DIR, console, ask_with_resume, confirm_exit
from i18n import t
from workspace_utils import (
    clean_model_reply,
    get_workspace_snapshot,
    get_file_tree,
    find_missing_visual_assets,
    ground_and_validate_spec,
    log_agent_trace,
)


EMPTY_REPLY = "(The model returned an empty reply. Rephrase your message, or press empty Enter to continue.)"


def load_companion_rules() -> str:
    prompt_file = BASE_DIR / "prompts" / ".companionPrompt.txt"
    return prompt_file.read_text(encoding="utf-8").strip() if prompt_file.exists() else ""


def run_companion_chat(companion_llm, workspace_dir: Path, is_revision: bool = False) -> str:
    rules = load_companion_rules()
    lang_rule = t("chat_lang_instruction")
    history = []

    if is_revision:
        console.print(Panel.fit(f"[bold cyan]{t('revision_active')}[/bold cyan]"))
        snapshot = get_workspace_snapshot(workspace_dir)
        file_tree = get_file_tree(workspace_dir)
        missing_assets = find_missing_visual_assets(workspace_dir)
        missing_str = "\n".join(f"- {m}" for m in missing_assets) if missing_assets else "None"

        init_prompt = (
            f"{lang_rule}\n\n{rules}\n\n"
            f"Exact Project File Tree:\n{file_tree}\n\n"
            f"Missing Visual Assets on Disk:\n{missing_str}\n\n"
            f"Existing Project Workspace Snapshot:\n{snapshot}\n\n"
            "Briefly summarize current project status and ask what the user wants to inspect, fix, or build next."
        )
        while True:
            try:
                t0 = time.perf_counter()
                raw_init = str(companion_llm.call(init_prompt))
                elapsed = time.perf_counter() - t0
                init_reply = clean_model_reply(raw_init) or EMPTY_REPLY
                log_agent_trace(workspace_dir, "00_chat_init", "COMPANION", init_prompt, raw_init, init_reply, elapsed)
                history.append(f"Companion: {init_reply}")
                console.print(Panel(Markdown(init_reply), title=f"Companion ({elapsed:.2f}s)", border_style="cyan"))
                break
            except KeyboardInterrupt:
                console.print(f"\n[yellow]{t('interrupted_chat')}[/yellow]")
                if confirm_exit(t):
                    raise SystemExit(0)
    else:
        console.print(Panel.fit(f"[bold cyan]{t('companion_active')}[/bold cyan]"))

    while True:
        user_msg = ask_with_resume(lambda: questionary.text(t("you_prompt")).ask(), t)
        if not user_msg.strip() or user_msg.strip().lower() in ("tamam", "done", "exit", "quit"):
            break
        history.append(f"User: {user_msg}")
        context_block = f"\nWorkspace File Tree:\n{get_file_tree(workspace_dir)}\n" if is_revision else ""
        prompt = (
            f"{lang_rule}\n\n{rules}\n{context_block}\n"
            f"Conversation History:\n" + "\n".join(history) + "\n\n"
            "Respond concisely. If everything is clear, instruct the user to press empty Enter to proceed."
        )
        while True:
            try:
                t0 = time.perf_counter()
                raw_reply = str(companion_llm.call(prompt))
                elapsed = time.perf_counter() - t0
                reply = clean_model_reply(raw_reply) or EMPTY_REPLY
                log_agent_trace(workspace_dir, "00_chat_turn", "COMPANION", prompt, raw_reply, reply, elapsed)
                history.append(f"Companion: {reply}")
                console.print(Panel(Markdown(reply), title=f"Companion ({elapsed:.2f}s)", border_style="cyan"))
                break
            except KeyboardInterrupt:
                console.print(f"\n[yellow]{t('interrupted_chat')}[/yellow]")
                if confirm_exit(t):
                    raise SystemExit(0)

    return "\n".join(history) if history else "No prior conversation."


def build_structured_prd(companion_llm, workspace_dir: Path, idea: str, gathered_notes: str, is_revision: bool = False) -> dict:
    file_tree = get_file_tree(workspace_dir)
    snapshot = get_workspace_snapshot(workspace_dir) if is_revision else "New project."
    missing_assets = find_missing_visual_assets(workspace_dir)
    missing_str = "\n".join(f"- {m}" for m in missing_assets) if missing_assets else "None"

    prompt = (
        "Output ONLY a single raw valid JSON object (no markdown fences, no commentary) summarizing the technical specification in English.\n"
        "CRITICAL: Every path in `target_file` and `context_files` MUST strictly match the Exact Project File Tree (or new valid paths).\n"
        f"Exact Project File Tree:\n{file_tree}\n\n"
        f"Missing Visual Assets on Disk:\n{missing_str}\n\n"
        f"Current Workspace Snapshot:\n{snapshot}\n\n"
        f"Is Revision: {is_revision}\nUser Idea: {idea}\nChat Notes:\n{gathered_notes}\n\n"
        "Required JSON schema:\n"
        '{"is_revision": true, "goal": "...", "changes": [{"target_file": "src/example.js", "root_cause": "...", "exact_instruction": "...", "context_files": ["src/other.js"]}], "visual_assets": [], "exclusions": "..."}'
    )
    t0 = time.perf_counter()
    raw_spec = str(companion_llm.call(prompt))
    elapsed = time.perf_counter() - t0
    grounded = ground_and_validate_spec(workspace_dir, raw_spec)
    log_agent_trace(workspace_dir, "00_spec_json", "COMPANION", prompt, raw_spec, grounded["raw_prd"], elapsed)

    summary_lines = [
        f"**Goal:** {escape(str(grounded['goal']))}",
        f"**Fast-Track Mode:** {'Active (Direct Coding)' if grounded['is_small_fix'] else 'Inactive (Full Architecture)'}",
        f"**Verified Target Files:** {escape(', '.join(c['target_file'] for c in grounded['verified_changes']) or 'New Project Files')}"
    ]
    console.print(Panel("\n".join(summary_lines), title=f"Verified Technical Package ({elapsed:.2f}s)", border_style="green"))
    return grounded
