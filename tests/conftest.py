import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import crewai  # noqa: F401
except ImportError:
    stub = types.ModuleType("crewai")

    class _Any:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs

        def kickoff(self):
            raise RuntimeError("stub Crew: replace via monkeypatch")

    stub.Agent = stub.Task = stub.Crew = _Any
    stub.LLM = _Any
    stub.Process = types.SimpleNamespace(sequential="sequential")
    sys.modules["crewai"] = stub
