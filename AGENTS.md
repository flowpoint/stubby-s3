# Repository Guidelines

## Project Structure & Module Organization
This repository is currently minimal: the root contains contributor-facing docs and will hold project metadata as the codebase grows. Keep the top level clean. Add application code under `src/`, tests under `tests/`, helper scripts under `scripts/`, and static assets or sample data under `assets/` only when needed. Prefer grouping code by feature or domain, for example `src/storage/` or `src/api/`, instead of creating many unrelated top-level folders.

## Build, Test, and Development Commands
No build system or package manifest is committed yet, so there are no repository-standard commands today. When adding tooling, expose a small, repeatable command surface from the repo root and document it in `README.md`. Good targets are:

- `make test` or `pytest`: run the automated test suite
- `make lint`: run formatting and lint checks
- `make run`: start the local development entry point

Prefer non-interactive commands that work in CI and local shells without manual setup beyond documented dependencies.

## Coding Style & Naming Conventions
Match the dominant style of the language you introduce and use its standard formatter before opening a PR. Keep directory names short and lowercase. Use `snake_case` for Python modules, `kebab-case` for shell scripts and documentation files, and descriptive names such as `tests/test_storage.py` instead of vague names like `misc.py`. Keep functions focused and avoid large utility files with mixed responsibilities.

## Testing Guidelines
Place tests in `tests/` and mirror the source layout where practical. Name test files after the unit under test, such as `tests/test_api.py` or `tests/storage/test_client.py`. Every new feature or bug fix should include automated coverage for the changed behavior. If a test cannot be added yet, explain the gap in the PR.

## Commit & Pull Request Guidelines
No Git history is available in this checkout, so use clear imperative commit subjects, for example `Add storage client skeleton`. Keep commits narrowly scoped. Pull requests should summarize the change, note validation steps, link the related issue when applicable, and include screenshots or sample output for user-facing behavior.

## Security & Configuration
Do not commit credentials, `.env` files, or service-specific secrets. Document required environment variables in `README.md` and provide safe defaults or example config files such as `.env.example`.
