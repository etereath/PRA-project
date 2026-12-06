param(
    [string]$RuntimeDb = "data\runtime\pra_runtime.sqlite3"
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$LocalEnvPath = Join-Path $PSScriptRoot "local_env.ps1"

Set-Location $ProjectRoot
$InstalledLauncher = Join-Path $ProjectRoot "data/runtime/operating-cycle-launcher.txt"
if ((Test-Path -LiteralPath $InstalledLauncher) -and
    ($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RuntimeDb) -eq (Join-Path $ProjectRoot "data\runtime\pra_runtime.sqlite3"))) {
    $Launcher = [IO.File]::ReadAllText($InstalledLauncher, [Text.Encoding]::UTF8).Trim()
    & pwsh.exe -NoProfile -File $Launcher -Mode Queue
    exit $LASTEXITCODE
}
$env:PYTHONIOENCODING = "utf-8"

$PythonExe = (& python -c "import sys; print(sys.executable)").Trim()
if (-not $PythonExe) {
    throw "Unable to resolve the active Python interpreter."
}

if (Test-Path $LocalEnvPath) {
    . $LocalEnvPath
}

& $PythonExe scripts/run_shadowbot_queue_services.py --runtime-db $RuntimeDb
exit $LASTEXITCODE
