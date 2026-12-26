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
    $candidates = '.agents/skills', '.claude/skills', '.codex/skills', 'my-skills-library', '.gemini/config/skills' |
        ForEach-Object { Join-Path $HOME $_ }
    $targets = @($candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Container })
    if ($targets.Count -eq 0) { $targets = @($candidates[0]) }
}

$skills = [ordered]@{
    'live-image-analysis' = 'skill'
    'ivis-batch-sop' = 'skills/ivis-batch-sop'
}
foreach ($target in $targets) {
    foreach ($name in $skills.Keys) {
        $destination = Join-Path $target $name
        $null = New-Item -ItemType Directory -Path $destination -Force
        Get-ChildItem -LiteralPath (Join-Path $repo $skills[$name]) -Force |
            Copy-Item -Destination $destination -Recurse -Force
        Write-Output "Installed $name in $destination"
    }
}
