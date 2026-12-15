import sys
from pathlib import Path
import questionary
from rich.markup import escape
from rich.panel import Panel
from config import DEFAULT_WORKSPACE, console, ask_with_resume
from i18n import t, set_language
from llm_factory import get_specialist_llms, ConfigError
from companion import run_companion_chat, build_structured_prd
from orchestrator import execute_pipeline


def _ask(fn):
    return ask_with_resume(fn, t)


def run_session():
    console.print(Panel.fit(f"[bold cyan]{t('welcome_title')}[/bold cyan]"))

    workspace_input = _ask(
        lambda: questionary.path(t("ask_workspace"), default=str(DEFAULT_WORKSPACE), only_directories=True).ask()
    )
    workspace_dir = Path(workspace_input).expanduser().resolve()
    workspace_dir.mkdir(parents=True, exist_ok=True)
    console.print(f"[bold green]{t('active_workspace')}[/bold green] {workspace_dir}\n")

    while True:
        mode = _ask(
            lambda: questionary.select(
                t("select_mode"),
                choices=[
                    questionary.Choice(t("mode_local"), value="free_local"),
                    questionary.Choice(t("mode_hybrid"), value="hybrid"),
                    questionary.Choice(t("mode_paid"), value="full_paid"),
                    questionary.Choice(t("menu_lang"), value="change_lang"),
                    questionary.Choice(t("menu_exit"), value="exit")
                ]
            ).ask()
        )
        if mode == "change_lang":
            lang = _ask(
                lambda: questionary.select(
                    "Select Language / Dil Secin:",
                    choices=[
                        questionary.Choice("English", value="en"),
                        questionary.Choice("Turkce", value="tr"),
                    ]
                ).ask()
            )
            set_language(lang)
            continue
        if mode == "exit":
            sys.exit(0)
        try:
            llms = get_specialist_llms(mode)
        except ConfigError as e:
            console.print(f"[bold red]{escape(str(e))}[/bold red]\n")
            continue
        break

    is_revision = False

    while True:
        if is_revision:
            start_choice = "chat"
        else:
            start_choice = _ask(
                lambda: questionary.select(
                    t("how_to_start"),
                    choices=[
                        questionary.Choice(t("start_chat"), value="chat"),
                        questionary.Choice(t("start_direct"), value="direct"),
                        questionary.Choice(t("start_revise"), value="revise")
                    ]
                ).ask()
            )
            if start_choice == "revise":
                is_revision = True
                start_choice = "chat"

        gathered_notes = "Direct specification without prior chat."
        has_chat = False

        if start_choice == "chat":
            gathered_notes = run_companion_chat(llms["COMPANION"], workspace_dir, is_revision=is_revision)
            has_chat = True

        idea = ""
        if not has_chat:
            while True:
                idea = _ask(lambda: questionary.text(t("direct_idea_prompt")).ask())
                if idea.strip():
                    break
                console.print(f"[yellow]{t('direct_idea_warn')}[/yellow]")

        structured_prd = build_structured_prd(llms["COMPANION"], workspace_dir, idea, gathered_notes, is_revision=is_revision)
        execute_pipeline(llms, workspace_dir, mode, structured_prd, is_revision=is_revision)

        next_action = _ask(
            lambda: questionary.select(
                t("next_action", workspace=workspace_dir),
                choices=[
                    questionary.Choice(t("start_revise"), value="revise"),
                    questionary.Choice(t("next_new"), value="new"),
                    questionary.Choice(t("menu_exit"), value="exit")
                ]
            ).ask()
        )
        if next_action == "revise":
            is_revision = True
            continue
        elif next_action == "new":
            return
        else:
            sys.exit(0)


def main():
    while True:
        run_session()


if __name__ == "__main__":
    main()
