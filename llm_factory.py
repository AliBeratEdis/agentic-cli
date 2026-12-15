import os
from dotenv import load_dotenv
from crewai import LLM
from config import ENV_PATH

load_dotenv(dotenv_path=ENV_PATH)


def get_specialist_llms(mode: str) -> dict:
    local_companion = LLM(
        model="ollama/gemma4:e2b",
        base_url="http://localhost:11434",
        context_window_size=12288,
        max_tokens=4096,
        timeout=300,
        temperature=0.3
    )
    local_architect = LLM(
        model="ollama/qwen3-fast",
        base_url="http://localhost:11434",
        context_window_size=16384,
        max_tokens=8192,
        timeout=900,
        temperature=0.1
    )
    local_code = LLM(
        model="ollama/qwen2.5-coder:7b",
        base_url="http://localhost:11434",
        context_window_size=16384,
        max_tokens=4096,
        timeout=600,
        temperature=0.1
    )

    if mode == "free_local":
        return {"COMPANION": local_companion, "ARCHITECT": local_architect, "CODE": local_code, "DOC": local_companion}

    if mode == "hybrid":
        paid_architect = LLM(
            model=os.getenv("HYBRID_ARCHITECT_MODEL", "anthropic/claude-opus-4-6"),
            api_key=os.getenv("ANTHROPIC_API_KEY") or os.getenv("OPENAI_API_KEY"),
            temperature=0.1
        )
        return {"COMPANION": local_companion, "ARCHITECT": paid_architect, "CODE": local_code, "DOC": local_companion}

    paid_general = LLM(model=os.getenv("PAID_GENERAL_MODEL", "openai/gpt-4o"), api_key=os.getenv("OPENAI_API_KEY"), temperature=0.3)
    paid_architect = LLM(model=os.getenv("PAID_ARCHITECT_MODEL", "openai/o3-mini"), api_key=os.getenv("OPENAI_API_KEY"), temperature=0.1)
    paid_code = LLM(model=os.getenv("PAID_CODE_MODEL", "anthropic/claude-opus-4-6"), api_key=os.getenv("ANTHROPIC_API_KEY"), temperature=0.1)
    return {"COMPANION": paid_general, "ARCHITECT": paid_architect, "CODE": paid_code, "DOC": paid_general}
