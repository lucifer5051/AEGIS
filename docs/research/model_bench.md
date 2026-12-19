# Local Specialist Model Benchmark

Recorded: 2026-12-19 (real measured output from `nvidia-smi`, `ollama list`, `ollama ps`, and `/api/chat`).

## Hardware & VRAM Fit

| Item | Measured Value |
|---|---|
| GPU | NVIDIA GeForce RTX 3050 6GB Laptop GPU |
| Total VRAM | 6144 MiB |
| Used VRAM (`qwen3.5:4b` resident, `num_ctx=8192`, 100% GPU) | 4127 MiB (`qwen3.5:4b` runner: 3.4 GB) |
| Free VRAM (with `qwen3.5:4b` loaded) | 1875 MiB |
| Installed Ollama models | `qwen3.5:4b` (`d8b0f5e9760c`, 3.3 GB) |

**7B–8B Q4 fit assessment:** A typical 7B–8B Q4 model requires ~4.7–5.5 GB for weights alone plus ~0.8–1.2 GB KV cache at `num_ctx=8192` — exceeding the **6144 MiB** VRAM ceiling (especially alongside Windows desktop/browser overhead). Therefore, a 7B–8B Q4 model will spill to CPU/RAM on this laptop GPU. No extra multi-GB model was pulled automatically.

## Measured Throughput (`qwen3.5:4b`, `think=False`, `num_ctx=8192`, warm, 100% GPU)

| Scenario | Elapsed (s) | Load (s) | Tokens | Tokens/sec |
|---|---:|---:|---:|---:|
| `research_to_pdf` | 3.11 | 0.032 | 123 | 45.7 |
| `summarize_pdf` | 1.09 | 0.022 | 47 | 48.3 |
| `draft_email_reply` | 1.26 | 0.025 | 55 | 48.2 |
| `make_spreadsheet` | 1.31 | 0.022 | 57 | 48.1 |
| `daily_brief` | 0.89 | 0.024 | 37 | 48.6 |
| **Average** | **1.53** | **0.025** | — | **47.8** |

**Key finding:** With default thinking enabled (`think` omitted), the same 5-prompt run timed out past 120s. Setting `think=False` reduced median response time to **1.26s** at **47.8 tok/s**.

## Full 10-Scenario N=5 Suite Status

| Model | Status | Notes |
|---|---|---|
| `qwen3.5:4b` | Partial (5-prompt latency/throughput **measured above**; full 10×N=5 tool-calling harness **UNVERIFIED**) | Only installed model |
| `phi4-mini` | **UNVERIFIED** (not pulled) | ~2.5 GB, candidate that fits 6 GB VRAM |
| `qwen3:8b` / `qwen3.5:9b` | **UNVERIFIED** (not pulled) | Exceeds comfortable 100%-GPU fit on 6 GB VRAM |

Raw JSON: [`model_bench.json`](model_bench.json).
