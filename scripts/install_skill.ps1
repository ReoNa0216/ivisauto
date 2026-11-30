param(
    [switch]$NoPip,
    [string]$TargetDir,
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot

if (-not $NoPip) {
    & $Python -m pip install -e $repo
    if ($LASTEXITCODE -ne 0) { throw "pip install failed (exit $LASTEXITCODE)." }
}

if ($TargetDir) {
    $targets = @($TargetDir)
} else {
    $candidates = '.agents/skills', '.claude/skills', '.codex/skills', 'my-skills-library' |
        ForEach-Object { Join-Path $HOME $_ }
    $targets = @($candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Container })
    if ($targets.Count -eq 0) { $targets = @($candidates[0]) }
}

foreach ($target in $targets) {
    $destination = Join-Path $target 'live-image-analysis'
    $null = New-Item -ItemType Directory -Path $destination -Force
    Get-ChildItem -LiteralPath (Join-Path $repo 'skill') -Force |
        Copy-Item -Destination $destination -Recurse -Force
    Write-Output "Installed live-image-analysis in $destination"
}
