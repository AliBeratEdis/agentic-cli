import os
import re
import json
import urllib.request
from dotenv import load_dotenv
from crewai import LLM
from config import ENV_PATH

load_dotenv(dotenv_path=ENV_PATH)

MODES = ("free_local", "hybrid", "full_paid")
PROVIDER_KEY_ENV = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
DEFAULT_MAX_PAID_CALLS = 60
_REASONING_MODEL_RE = re.compile(r"(^|/)o\d")


class ConfigError(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


def ollama_base_url() -> str:
    host = os.getenv("OLLAMA_HOST", "").strip() or "http://localhost:11434"
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"
    host = host.replace("//0.0.0.0", "//localhost").rstrip("/")
    if host.startswith("http://") and not re.search(r":\d+$", host):
        host += ":11434"
    return host


def local_model_names() -> dict:
    return {
        "COMPANION": os.getenv("LOCAL_COMPANION_MODEL", "gemma4:e2b"),
        "ARCHITECT": os.getenv("LOCAL_ARCHITECT_MODEL", "qwen3-fast"),
        "CODE": os.getenv("LOCAL_CODE_MODEL", "qwen2.5-coder:7b"),
    }


def installed_ollama_models(timeout: float = 3.0) -> set[str] | None:
    try:
        with urllib.request.urlopen(f"{ollama_base_url()}/api/tags", timeout=timeout) as resp:
            data = json.load(resp)
    except Exception:
        return None
    return {m.get("name", "") for m in data.get("models", [])}


def _tag(name: str) -> str:
    return name if ":" in name else f"{name}:latest"


def check_local_models(roles: list[str]) -> None:
    names = local_model_names()
    installed = installed_ollama_models()
    if installed is None:
        raise ConfigError(f"Cannot reach Ollama at {ollama_base_url()}. Start it with `ollama serve` (or set OLLAMA_HOST).")
    have = {_tag(n) for n in installed}
    missing = list(dict.fromkeys(names[r] for r in roles if _tag(names[r]) not in have))
    if missing:
        lines = []
        for m in missing:
            hint = "   (custom alias, e.g.: ollama cp qwen3:4b qwen3-fast)" if m == "qwen3-fast" else ""
            lines.append(f"- ollama pull {m}{hint}")
        raise ConfigError("Missing Ollama models:\n" + "\n".join(lines))


def _local_llm(model: str, ctx: int, max_tokens: int, timeout: int, temperature: float):
    return LLM(
        model=f"ollama/{model}",
        base_url=ollama_base_url(),
        context_window_size=ctx,
        max_tokens=max_tokens,
        timeout=timeout,
        temperature=temperature,
    )


def _paid_llm(model: str, temperature: float, missing_keys: dict):
    provider = model.split("/", 1)[0].lower()
    env_name = PROVIDER_KEY_ENV.get(provider)
    kwargs = {"model": model}
    if env_name:
        key = os.getenv(env_name, "").strip()
        if key in ("", "NA"):
            missing_keys.setdefault(env_name, []).append(model)
            return None
        kwargs["api_key"] = key
    if not _REASONING_MODEL_RE.search(model.lower()):
        kwargs["temperature"] = temperature
    return LLM(**kwargs)


def _raise_if_keys_missing(missing_keys: dict):
    if missing_keys:
        lines = [f"- {env} (needed by {', '.join(models)})" for env, models in missing_keys.items()]
        raise ConfigError(f"Missing API keys. Add them to {ENV_PATH}:\n" + "\n".join(lines))


def get_specialist_llms(mode: str, preflight: bool = True) -> dict:
    if mode not in MODES:
        raise ConfigError(f"Unknown mode '{mode}'.")

    names = local_model_names()

    if mode == "free_local":
        if preflight:
            check_local_models(["COMPANION", "ARCHITECT", "CODE"])
        companion = _local_llm(names["COMPANION"], 12288, 4096, 300, 0.3)
        architect = _local_llm(names["ARCHITECT"], 16384, 8192, 900, 0.1)
        code = _local_llm(names["CODE"], 16384, 4096, 600, 0.1)
        return {"COMPANION": companion, "ARCHITECT": architect, "CODE": code, "DOC": companion}

    if mode == "hybrid":
        if preflight:
            check_local_models(["COMPANION", "CODE"])
        missing: dict = {}
        paid_architect = _paid_llm(os.getenv("HYBRID_ARCHITECT_MODEL", "anthropic/claude-opus-4-6"), 0.1, missing)
        _raise_if_keys_missing(missing)
        companion = _local_llm(names["COMPANION"], 12288, 4096, 300, 0.3)
        code = _local_llm(names["CODE"], 16384, 4096, 600, 0.1)
        return {"COMPANION": companion, "ARCHITECT": paid_architect, "CODE": code, "DOC": companion}

    missing = {}
    paid_general = _paid_llm(os.getenv("PAID_GENERAL_MODEL", "openai/gpt-4o"), 0.3, missing)
    paid_architect = _paid_llm(os.getenv("PAID_ARCHITECT_MODEL", "openai/o3-mini"), 0.1, missing)
    paid_code = _paid_llm(os.getenv("PAID_CODE_MODEL", "anthropic/claude-opus-4-6"), 0.1, missing)
    _raise_if_keys_missing(missing)
    return {"COMPANION": paid_general, "ARCHITECT": paid_architect, "CODE": paid_code, "DOC": paid_general}


class CallBudget:
    """Caps paid model calls made by the build stage (full_paid mode only).

    In hybrid mode the only paid role is the Architect, which is already bounded to 3 attempts.
    """

    def __init__(self, mode: str, max_calls: int | None = None):
        self.enforced = mode == "full_paid"
        if max_calls is None:
            try:
                max_calls = int(os.getenv("ARCH_MAX_PAID_CALLS", DEFAULT_MAX_PAID_CALLS))
            except ValueError:
                max_calls = DEFAULT_MAX_PAID_CALLS
        self.max_calls = max_calls
        self.used = 0

    def charge(self, role: str = "CODE") -> None:
        if not self.enforced:
            return
        self.used += 1
        if self.max_calls > 0 and self.used > self.max_calls:
            raise BudgetExceeded(
                f"Paid model call limit reached ({self.max_calls}). Work done so far was kept. "
                "Raise ARCH_MAX_PAID_CALLS to continue (0 = unlimited)."
            )

    def describe_worst_case(self, plan_data: dict) -> str:
        if not self.enforced:
            return ""
        domains = plan_data.get("domains", {})
        worst = 3 * len(domains.get("code_architecture", [])) + len(domains.get("documentation_and_other", []))
        limit = f"limit {self.max_calls}" if self.max_calls > 0 else "no limit"
        return f"Paid mode: worst case {worst} model calls ({limit}; ARCH_MAX_PAID_CALLS)."
