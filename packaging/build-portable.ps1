param(
    [Parameter(Mandatory=$true)][string]$OutputRoot,
    [string]$BuildTools = ""
)
$ErrorActionPreference = "Stop"
$Project = Split-Path -Parent $PSScriptRoot
$OutputRoot = [System.IO.Path]::GetFullPath($OutputRoot)
if ($OutputRoot.StartsWith($Project + [System.IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or $OutputRoot -eq $Project) {
    throw "Choose an output directory outside the project."
}
$Python = Join-Path $Project ".venv\Scripts\python.exe"
if (!(Test-Path -LiteralPath $Python)) { throw "The project Python environment is missing." }
New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
if ($BuildTools) {
    $env:PYTHONPATH = [System.IO.Path]::GetFullPath($BuildTools)
}
try {
    & $Python -m PyInstaller --noconfirm --distpath (Join-Path $OutputRoot "portable") --workpath (Join-Path $OutputRoot "build") (Join-Path $PSScriptRoot "NatureStudio.spec")
    if ($LASTEXITCODE -ne 0) { throw "Portable build failed with exit code $LASTEXITCODE." }
} finally {
    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
}
