$ErrorActionPreference = 'Stop'
function Invoke-Checked { param([scriptblock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Command failed with exit code $LASTEXITCODE" }
}
Invoke-Checked { uv sync --frozen }
Invoke-Checked { uv run ruff check app tests migrations }
Invoke-Checked { uv run mypy app --follow-imports=silent }
Invoke-Checked { uv run pytest -q }
