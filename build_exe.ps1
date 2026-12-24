$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

Write-Host "Running tests..."
$testTemp = Join-Path ([System.IO.Path]::GetTempPath()) "TJRAssemblyAssignment-pytest"
python -m pytest -q --basetemp $testTemp
if ($LASTEXITCODE -ne 0) { throw "Tests failed; packaging stopped." }

Write-Host "Building TJR Assembly Assignment onedir package..."
python -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name TJRAssemblyAssignment `
    --contents-directory . `
    --add-data "templates;templates" `
    --add-data "static;static" `
    app.py
if ($LASTEXITCODE -ne 0) { throw "Build failed; packaging stopped." }

New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "dist\TJRAssemblyAssignment\instance.assembly\backups") | Out-Null

$version = (python -c "from config import Config; print(Config.APP_VERSION)").Trim()
if ($LASTEXITCODE -ne 0 -or -not $version) { throw "Could not read APP_VERSION." }
$releaseName = "Assembly-$version"
$releaseDir = Join-Path $PSScriptRoot "release"
New-Item -ItemType Directory -Force -Path $releaseDir | Out-Null
$archivePath = Join-Path $releaseDir "$releaseName.zip"
Compress-Archive -LiteralPath (Join-Path $PSScriptRoot "dist\TJRAssemblyAssignment") -DestinationPath $archivePath -Force

Write-Host ""
Write-Host "Build complete: $PSScriptRoot\dist\TJRAssemblyAssignment"
Write-Host "Update package: $archivePath"
Write-Host "Run: .\dist\TJRAssemblyAssignment\TJRAssemblyAssignment.exe"
