# Development

This repository is set up to develop the PoolCop custom component using a Home Assistant devcontainer.

## Quick start

1. Open in VS Code and run "Dev Containers: Reopen in Container".
2. After the container is ready:
   - Tests: `docker exec -w /workspaces/hass-poolcop <container> pytest tests/ -v --cov --cov-report=term-missing`
   - Lint/format: Run "ruff-lint" / "ruff-fix" / "format" tasks
   - Validate manifest: Run "hassfest"
   - Run Home Assistant: Run "run-home-assistant" (component is symlinked to `/config/custom_components/poolcop`)

## Local library development

The devcontainer mounts the folder that holds this repository at `/workspaces`, so checkouts next to it are visible in the container. When creating the container, `.devcontainer/install_deps.py` installs each requirement from `manifest.json` in editable mode if a sibling checkout has the same project name in its `pyproject.toml` (for example `python-aiopoolcop` next to `hass-poolcop`), and from PyPI otherwise. Changes to the library are then reflected immediately without rebuilding.

## Pre-commit

Pre-commit is installed and hooks are configured. It runs Ruff (lint and format), codespell and basic file checks.

## Coverage targets

- hass-poolcop custom components: 100%
- python-aiopoolcop library: 99%+

Run the full suite with coverage:
```bash
docker exec -w /workspaces/hass-poolcop <container> pytest tests/ -v --cov --cov-report=term-missing
```

## Troubleshooting

- If pytest isn't found, ensure you're inside the devcontainer.
- If HA doesn't see the component, check the symlink at `/config/custom_components/poolcop`.
