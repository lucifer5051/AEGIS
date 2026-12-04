# Real-Model Smoke Test Tables

Real-model smoke test tables (`docs/smoke/<UTC date>_<model>.md`) will be added here after a local chat model (`qwen3.5:4b` and/or `nemotron-3.5-bolt:e4b`) is installed in Ollama.

## Commands to Generate

```bash
python -m src.cli whatsapp smoke-test --model qwen3.5:4b
python -m src.cli whatsapp smoke-test --model nemotron-3.5-bolt:e4b
```

Raw JSON outputs are written to `smoke_results/` (gitignored).
