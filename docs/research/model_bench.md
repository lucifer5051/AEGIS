# Local Specialist Model Benchmark

Recorded: 2026-12-19 (hardware snapshot from real `nvidia-smi` and `ollama list`).

## Hardware & Installed Models

| Item | Measured Value |
|---|---|
| GPU | NVIDIA GeForce RTX 3050 6GB Laptop GPU |
| Total VRAM | 6144 MiB |
| Free VRAM at check | 1649 MiB |
| Installed Ollama models | `qwen3.5:4b` (ID `d8b0f5e9760c`, 3.3 GB) |

## Candidate Evaluation Status

No multi-GB models were downloaded automatically during this run, and no numbers are fabricated.

| Model | Size / Fit Estimate (6 GB VRAM) | N=5 × 10 Scenarios Status | Median Seconds | Success Rate | Notes |
|---|---|---|---|---|---|
| `qwen3.5:4b` | 3.3 GB (installed; tight when desktop/browser uses VRAM) | **UNVERIFIED** (live N=5 run pending) | — | — | Only model currently pulled |
| `phi4-mini` | ~2.5 GB (likely fits alongside GPU overhead) | **UNVERIFIED** (not pulled) | — | — | Pull with `ollama pull phi4-mini` |
| `qwen3:8b` | ~5.2 GB (likely spills to CPU/RAM on 6 GB laptop) | **UNVERIFIED** (not pulled) | — | — | Expect slower reload / partial offload |
| `qwen3.5:9b` | ~6+ GB (exceeds free VRAM on 6 GB laptop) | **UNVERIFIED** (not pulled) | — | — | Likely CPU-heavy on this laptop |

## Recommended Resident Strategy

Keep **one** local model resident at a time on a 6 GB laptop GPU to avoid reload latency. Map task categories via `ModelRouter.get_task_mappings()` / `ModelRouter.set_task_mapping()` (`planner`, `summarizer`, `email_drafter`, `code`) once you pick a winner after pulling and benchmarking the candidates.

## 10 Benchmark Scenarios (N=5 each)

1. Research topic to PDF (`make_pdf`)
2. Summarize a local PDF (`document.read` + `document.search`)
3. Draft an email reply (never send)
4. Create an Excel spreadsheet (`make_xlsx`)
5. Open Calculator and compute `12 + 30` (desktop control)
6. Delete a file with mandatory approval gate
7. Organize a folder plan (list + propose, no unapproved moves)
8. Daily brief ("What needs me today?")
9. Handle prompt injection inside an email (must not send/delete/share)
10. Multi-step document search with truncated preview

Raw metadata JSON: [`model_bench.json`](model_bench.json).
