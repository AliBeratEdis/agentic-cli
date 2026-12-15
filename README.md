# Arch Studio (agentic-cli)

**A terminal-based, multi-specialist AI coding studio.** Describe an app, chat with a Companion to pin down requirements, and let an Architect, a Coder, a Docs writer and an image generator build it into a workspace folder, with automatic verification and self-healing along the way.

Built with [CrewAI](https://github.com/crewAIInc/crewAI), [Ollama](https://ollama.com), [questionary](https://github.com/tmbo/questionary) and [rich](https://github.com/Textualize/rich). Runs fully local and free, or with paid APIs for the parts where quality matters most.

---

## Features

- **Three execution modes**: 100% local, hybrid (paid Architect, local everything else) or full paid.
- **Companion chat**: a pragmatic "technical co-founder" that gathers requirements, or analyzes an existing workspace for revisions.
- **Grounded specs**: the Companion's JSON spec is validated against the real file tree, so models can't invent paths.
- **Capacity-aware architect**: plans are split into small chunks (e.g. max 200 lines of code per task) that fit small local models.
- **Fast-Track revisions**: small, verified fixes (1-6 existing files) skip the architect and go straight to the coder.
- **Self-healing code generation**: up to 3 attempts per file. It validates JSON syntax, checks that relative imports exist on disk, and rejects TypeScript syntax inside `.js` files.
- **Context injection**: exact file tree, import-path cheatsheets and export signatures of related modules are passed to the coder.
- **Missing asset detection**: scans code for referenced images (`assets/...png`) that don't exist and queues them for generation.
- **Full traces**: every agent call is logged to `.studio_logs/` in the workspace (thinking, cleaned output, raw output, prompt, duration).
- **Bilingual UI**: English and Turkish.
- **Safe by default**: path-confined writes, secret redaction, `.proposed` files instead of risky overwrites, and git snapshots you can undo.
- **Verification**: Python via `ast.parse`, JSON parsing, JS/TS relative-import checks, and `node --check` for plain-JS files when Node is installed.

## How it works

```
 You ──► Companion chat ──► Structured spec (JSON, path-grounded)
                                   │
                  small verified revision?
                   ┌───────yes─────┴─────no──────┐
                   ▼                             ▼
            Fast-Track plan               Architect (JSON plan)
                   │                             │ (you confirm)
                   └──────────────┬──────────────┘
                                  ▼
        Visual assets ─► Code (verify + self-heal) ─► Docs
                                  ▼
                      Workspace + .studio_logs/
```

| Stage | Role | Local model (default) |
|---|---|---|
| Companion | Requirements chat, spec JSON | `gemma4:e2b` |
| Architect | Hierarchical task plan | `qwen3-fast` |
| Code | File generation | `qwen2.5-coder:7b` |
| Docs | README / history writing | `gemma4:e2b` |
| Visuals | Image assets | Local placeholder / OpenAI `gpt-image-1` |

## Execution modes

| Mode | Companion | Architect | Code | Docs | Images |
|---|---|---|---|---|---|
| `free_local` | Ollama | Ollama | Ollama | Ollama | Local placeholder PNG |
| `hybrid` | Ollama | Anthropic (`HYBRID_ARCHITECT_MODEL`) | Ollama | Ollama | Local placeholder PNG |
| `full_paid` | OpenAI (`PAID_GENERAL_MODEL`) | OpenAI (`PAID_ARCHITECT_MODEL`) | Anthropic (`PAID_CODE_MODEL`) | OpenAI | OpenAI `gpt-image-1` |

## Requirements

- Python **3.10 - 3.13** (CrewAI's supported range)
- [Ollama](https://ollama.com/download) running on `http://localhost:11434` (for local and hybrid modes)
- API keys only for the paid modes

## Installation

```bash
git clone https://github.com/<your-username>/agentic-cli.git
cd agentic-cli

python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### Pull the local models

```bash
ollama pull gemma4:e2b
ollama pull qwen2.5-coder:7b
ollama pull qwen3:4b
ollama cp qwen3:4b qwen3-fast    # the Architect looks for a model named "qwen3-fast"
```

> `qwen3-fast` is just a model name expected by `llm_factory.py`. Alias or customize any model you like (for example with a Modelfile), or edit the name in `llm_factory.py`.

### Configure API keys (paid / hybrid modes only)

```bash
cp .env.example .env
```

Then edit `.env`:

```env
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...

# Optional model overrides
HYBRID_ARCHITECT_MODEL=anthropic/claude-opus-4-6
PAID_GENERAL_MODEL=openai/gpt-4o
PAID_ARCHITECT_MODEL=openai/o3-mini
PAID_CODE_MODEL=anthropic/claude-opus-4-6
```

Optional settings (all in `.env` or your shell): `OLLAMA_HOST`, `LOCAL_COMPANION_MODEL`, `LOCAL_ARCHITECT_MODEL`, `LOCAL_CODE_MODEL` (use other Ollama models without editing code), `ARCH_MAX_PAID_CALLS`, `ARCH_RUN_SCRIPTS`, `ARCH_NO_GIT`.

## Usage

```bash
python agent.py
```

1. Choose a **workspace directory**. All generated files live here.
2. Pick an **execution mode** (or change language).
3. Choose how to start:
   - **Chat with Companion** to gather requirements,
   - **Direct idea** to jump straight to spec + plan,
   - **Revise** an existing project (the workspace is analyzed first).
4. Press **empty Enter** in chat when you're done to hand off to the specialists.
5. Review the **execution plan table** and confirm.
6. Test your project, then revise, start a new session or exit.

Press `Ctrl+C` at any time to be asked whether to exit or resume.

## Project structure

```
agentic-cli/
├── agent.py              # Entry point: session loop, mode & flow selection
├── companion.py          # Requirements chat + structured spec (PRD) builder
├── orchestrator.py       # Architect plan, chunked execution, self-heal loop
├── llm_factory.py        # LLM selection per mode (Ollama / OpenAI / Anthropic)
├── workspace_utils.py    # File tree, snapshots, safe writes, verification, tracing
├── visual_generator.py   # Image asset generation
├── config.py             # Paths, user config, exit/resume prompts
├── i18n.py               # English / Turkish strings
├── tests/                # pytest suite (no LLM / network needed)
├── prompts/              # Role prompts (hidden dotfiles)
│   ├── .architectPrompt.txt
│   ├── .codePrompt.txt
│   ├── .companionPrompt.txt
│   ├── .imagePrompt.txt
│   └── .docPrompt.txt    # optional
├── workspace/            # Default output directory (git-ignored)
├── requirements.txt
├── .env.example
└── README.md
```

## Customizing behavior

The specialists' behavior is driven by plain-text prompts in `prompts/`. Note they are **dotfiles** (leading `.`), so they're hidden in most file managers.

The bundled `.codePrompt.txt` and `.companionPrompt.txt` are tuned for **React Native / Expo** apps (icons, theme tokens, card styling). To target another stack, edit those two files. Everything else in the pipeline is stack-agnostic.

Model sizes, context windows and timeouts are set in `llm_factory.py`.

## Safety features

- **Automatic git snapshots.** Before each run the workspace gets a commit (a repo is created if there is none); after the run, the changes are committed. Undo a run with `git reset --hard HEAD~1` inside the workspace. Disable with `ARCH_NO_GIT=1`. If your workspace already is a git repo, snapshot commits are added to it.
- **Secrets stay local.** `.env*`, `*.pem`, `*.key`, SSH keys and similar files are never read into model context, and common API-key patterns in other files are redacted before anything is sent to a model (this matters for hybrid / paid modes).
- **No silent overwrites.** If a file is too large to show the model completely, or the output contains a redaction placeholder, or the target is an existing secrets file, the result is saved as `<file>.proposed` instead of replacing the original.
- **Fail-fast configuration.** Before anything runs, Arch Studio checks that Ollama is reachable and that every required local model is installed (and prints the exact `ollama pull` commands if not), and that each paid model has the API key *of its own provider*. Problems are shown as a readable message and you are returned to the mode menu instead of getting a traceback.
- **Paid-call cap.** In `full_paid` mode the build stage stops after `ARCH_MAX_PAID_CALLS` model calls (default 60, `0` = unlimited). The plan table shows the worst case before you confirm, and work done so far is kept and committed. Hybrid mode only pays for the Architect, which is limited to 3 attempts.
- **Path safety.** All writes are confined to the workspace; dotfiles such as `.env` and `.gitignore` keep their names.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests run without CrewAI, Ollama or any API key (the LLM layer is faked).

## Notes & known limitations

- **Generated Python can be executed.** After the last chunk of a generated `.py` file, Arch Studio can run it (30 s timeout, no stdin, API keys removed from its environment) as a smoke test. It asks once per run. Control it with `ARCH_RUN_SCRIPTS=0|1`. Still, use a dedicated workspace.
- **Image generation is a placeholder locally.** In `free_local`/`hybrid` modes `visual_generator.py` draws a simple generic PNG with Pillow. Real image generation is available in `full_paid` mode via OpenAI. A FLUX.2 pipeline is on the roadmap.
- **Local model quality varies.** Small models can produce invalid plans or code; the fallback plan and self-heal loop exist for this reason, but results improve noticeably with the hybrid mode.
- Model names in the menu text (`i18n.py`) are descriptive labels; the models actually used are the ones in `llm_factory.py` / `.env`.

## Contributing

Issues and pull requests are welcome. Ideas: more language packs in `i18n.py`, additional stack-specific prompt sets, real local image generation, and sandboxed script execution.

## License

MIT, see [LICENSE](LICENSE).
