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
    --name TJRAssemblyAssignment `
    --contents-directory . `
    --add-data "templates;templates" `
    --add-data "static;static" `
    app.py

New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "dist\TJRAssemblyAssignment\instance.assembly\backups") | Out-Null

Write-Host ""
Write-Host "Build complete: $PSScriptRoot\dist\TJRAssemblyAssignment"
Write-Host "Run: .\dist\TJRAssemblyAssignment\TJRAssemblyAssignment.exe"
