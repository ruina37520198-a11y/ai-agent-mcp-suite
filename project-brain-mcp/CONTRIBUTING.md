# Contributing to project-brain-mcp

Thank you for contributing! `project-brain-mcp` intentionally stays **zero-dependency** (Python >= 3.10 standard library only) so any developer can install and run it offline in seconds.

## Development Setup

```bash
git clone https://github.com/your-org/project-brain-mcp.git
cd project-brain-mcp
```

Run tests without needing third-party packages:

```bash
# Linux / macOS
PYTHONPATH=src python3 -B -m unittest discover -s tests -v

# Windows PowerShell
$env:PYTHONPATH='src'; $env:PYTHONIOENCODING='utf-8'; python -B -m unittest discover -s tests -v
```

Run the self-guard before committing:

```bash
# Windows PowerShell
$env:PYTHONPATH='src'; python -B -m project_brain.cli guard --staged
```

## Guidelines

1. Keep runtime dependencies empty (`dependencies = []`).
2. Never hardcode local user paths, credentials, or product-specific rules in core engine code; put domain behavior in presets or `.project-brain.json`.
3. Add regression tests in `tests/` for every new parser, guard rule, or CLI subcommand.
