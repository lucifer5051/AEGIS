# Documentation Guide

This page is the starting point for the project's documentation. Use it to find the right document instead of searching through every Markdown file.

## Start here

| If you want to... | Read |
|---|---|
| Understand the project | [Main README](../README.md) |
| See a guided demonstration | [Demo Script](DEMO_SCRIPT.md) |
| Check implemented and experimental features | [Feature Status](FEATURE_STATUS.md) |
| See known limitations | [Known Issues](KNOWN_ISSUES.md) |
| Set up the web interface | [Web UI](WEB_UI.md) |
| Understand the security model | [Desktop Security](DESKTOP_SECURITY.md) |
| Understand permission levels | [Permission Levels](PERMISSION_LEVELS.md) |
| Configure external tools | [MCP and Connectors](MCP_AND_CONNECTORS.md) |
| Understand the WhatsApp workflow | [WhatsApp Agent](WHATSAPP_AGENT.md) |
| Reproduce the evaluation | [Evaluation](EVALUATION.md) |
| Explore related research | [Related Work](RELATED_WORK.md) |

## Documentation areas

| Area | Location | Contents |
|---|---|---|
| Core project guides | `docs/` | Project state, feature status, known issues, demo and operational guides |
| Architecture | [docs/architecture](architecture/README.md) | System structure, data relationships, fast path, performance architecture |
| Technical specifications | [docs/specifications](specifications/) | Detailed subsystem and design specifications |
| Security and audits | `docs/` | Security reviews, database encryption, gateway and policy audits |
| Evaluation and smoke tests | [docs/smoke](smoke/README.md), [eval](../eval/) | Test scenarios, model smoke-test records, evaluation evidence |
| Research material | [Research Evidence Package](../AEGIS_RESEARCH_PACKAGE/AEGIS_RESEARCH_README.md) | Repository audit, benchmark scripts, datasets, results, figures and reproducibility |

## Reading guidance

- Treat specifications as design documentation, not automatic proof that every described feature is implemented.
- Use feature-status and known-issues documents for current maturity and limitations.
- Prefer reproducible test output and source-code references over undated claims in older progress reports.
- Research-package measurements are tied to the environment and commit recorded in that package. Re-run them before citing results in a publication.

## Contributing to documentation

Keep documents focused. Update the relevant guide when behaviour changes, link related documents rather than duplicating long explanations, and date environment-specific measurements. Do not delete historical audit or planning documents merely because they are no longer the first place a reader should look.
