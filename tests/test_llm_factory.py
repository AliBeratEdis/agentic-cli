import pytest

import llm_factory as lf


class FakeLLM:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(lf, "LLM", FakeLLM)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "HYBRID_ARCHITECT_MODEL", "PAID_GENERAL_MODEL",
                 "PAID_ARCHITECT_MODEL", "PAID_CODE_MODEL", "OLLAMA_HOST", "ARCH_MAX_PAID_CALLS",
                 "LOCAL_COMPANION_MODEL", "LOCAL_ARCHITECT_MODEL", "LOCAL_CODE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(lf, "installed_ollama_models", lambda timeout=3.0: {"gemma4:e2b", "qwen3-fast:latest", "qwen2.5-coder:7b"})


def test_hybrid_never_sends_openai_key_to_anthropic(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-only")
    with pytest.raises(lf.ConfigError) as err:
        lf.get_specialist_llms("hybrid")
    assert "ANTHROPIC_API_KEY" in str(err.value) and "sk-openai-only" not in str(err.value)


def test_hybrid_uses_matching_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-real")
    llms = lf.get_specialist_llms("hybrid")
    assert llms["ARCHITECT"].kwargs["api_key"] == "sk-ant-real"
    assert llms["CODE"].kwargs["model"].startswith("ollama/")


def test_placeholder_key_counts_as_missing(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "NA")
    with pytest.raises(lf.ConfigError):
        lf.get_specialist_llms("hybrid")


def test_full_paid_reports_all_missing_keys_at_once():
    with pytest.raises(lf.ConfigError) as err:
        lf.get_specialist_llms("full_paid")
    msg = str(err.value)
    assert "OPENAI_API_KEY" in msg and "ANTHROPIC_API_KEY" in msg


def test_reasoning_models_get_no_temperature(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k2")
    llms = lf.get_specialist_llms("full_paid")
    assert "temperature" not in llms["ARCHITECT"].kwargs
    assert llms["COMPANION"].kwargs["temperature"] == 0.3
    assert llms["CODE"].kwargs["api_key"] == "k2"


def test_free_local_needs_no_keys():
    llms = lf.get_specialist_llms("free_local")
    assert set(llms) == {"COMPANION", "ARCHITECT", "CODE", "DOC"}
    assert llms["ARCHITECT"].kwargs["model"] == "ollama/qwen3-fast"


def test_preflight_reports_missing_models_with_commands(monkeypatch):
    monkeypatch.setattr(lf, "installed_ollama_models", lambda timeout=3.0: {"gemma4:e2b"})
    with pytest.raises(lf.ConfigError) as err:
        lf.get_specialist_llms("free_local")
    msg = str(err.value)
    assert "ollama pull qwen2.5-coder:7b" in msg and "ollama pull qwen3-fast" in msg and "ollama cp" in msg


def test_preflight_unreachable_ollama(monkeypatch):
    monkeypatch.setattr(lf, "installed_ollama_models", lambda timeout=3.0: None)
    with pytest.raises(lf.ConfigError) as err:
        lf.get_specialist_llms("free_local")
    assert "ollama serve" in str(err.value)


def test_hybrid_does_not_require_local_architect_model(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(lf, "installed_ollama_models", lambda timeout=3.0: {"gemma4:e2b", "qwen2.5-coder:7b"})
    assert lf.get_specialist_llms("hybrid")["ARCHITECT"].kwargs["api_key"] == "k"


def test_ollama_host_normalization(monkeypatch):
    assert lf.ollama_base_url() == "http://localhost:11434"
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0")
    assert lf.ollama_base_url() == "http://localhost:11434"
    monkeypatch.setenv("OLLAMA_HOST", "192.168.1.5:9999")
    assert lf.ollama_base_url() == "http://192.168.1.5:9999"


def test_unknown_mode_is_rejected():
    with pytest.raises(lf.ConfigError):
        lf.get_specialist_llms("turbo")


def test_budget_only_enforced_in_full_paid():
    for mode in ("free_local", "hybrid"):
        b = lf.CallBudget(mode, max_calls=1)
        for _ in range(5):
            b.charge("CODE")
    b = lf.CallBudget("full_paid", max_calls=2)
    b.charge(); b.charge()
    with pytest.raises(lf.BudgetExceeded):
        b.charge()


def test_budget_env_and_unlimited(monkeypatch):
    monkeypatch.setenv("ARCH_MAX_PAID_CALLS", "0")
    b = lf.CallBudget("full_paid")
    for _ in range(500):
        b.charge()
    monkeypatch.setenv("ARCH_MAX_PAID_CALLS", "garbage")
    assert lf.CallBudget("full_paid").max_calls == lf.DEFAULT_MAX_PAID_CALLS


def test_worst_case_note():
    plan = {"domains": {"code_architecture": [{}, {}], "documentation_and_other": [{}]}}
    assert "worst case 7" in lf.CallBudget("full_paid", max_calls=10).describe_worst_case(plan)
    assert lf.CallBudget("hybrid").describe_worst_case(plan) == ""
