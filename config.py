import os
import json
from pathlib import Path
import questionary
from rich.console import Console

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
DEFAULT_WORKSPACE = BASE_DIR / "workspace"
USER_CONFIG_PATH = Path.home() / ".arch_studio_config.json"

console = Console()


def load_user_config() -> dict:
    try:
        if USER_CONFIG_PATH.exists():
            return json.loads(USER_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"language": "en"}


def save_user_config(updates: dict):
    data = load_user_config()
    data.update(updates)
    try:
        USER_CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def confirm_exit(t_fn) -> bool:
    try:
        answer = questionary.confirm(t_fn("confirm_exit_q"), default=False).ask()
        if answer is True:
            console.print(f"[yellow]{t_fn('exiting')}[/yellow]")
            os._exit(0)
        return False
    except KeyboardInterrupt:
        console.print(f"\n[yellow]{t_fn('force_exit')}[/yellow]")
        os._exit(0)


def ask_with_resume(prompt_fn, t_fn):
    while True:
        try:
            res = prompt_fn()
            if res is None:
                if confirm_exit(t_fn):
                    os._exit(0)
                continue
            return res
        except KeyboardInterrupt:
            console.print("")
            if confirm_exit(t_fn):
                os._exit(0)
