<#
.SYNOPSIS
    Build Mellon-Setup-<version>.exe: frozen GUI + MCP server.

.DESCRIPTION
    powershell -ExecutionPolicy Bypass -File packaging\build.ps1

    Needs uv, git, Inno Setup 6 and internet access (PyPI). Everything is
    created under build\ in the package directory; the installer lands in
    build\Mellon-Setup-<version>.exe.
#>
param(
    [string]$Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
)

$ErrorActionPreference = 'Stop'

$PyInstallerVersion = '6.22.3'

$Pkg = Split-Path -Parent $PSScriptRoot      # ...\mellon\mellon (pyproject.toml)
$Root = Split-Path -Parent $Pkg              # outer repo (req-test.bundle)
$Build = Join-Path $Pkg 'build'

function Exec([scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "command failed with exit code ${LASTEXITCODE}: $Command" }
}

if (-not (Test-Path $Iscc)) { throw "Inno Setup not found at $Iscc (pass -Iscc <path to ISCC.exe>)" }

# Build with a minimal PATH: PyInstaller hooks copy DLLs they find on PATH, and
# a foreign OpenSSL (e.g. from a password manager) once replaced CPython's.
$uv = (Get-Command uv).Source
$git = (Get-Command git).Source
$env:PATH = @(
    "$env:SystemRoot\system32", $env:SystemRoot, "$env:SystemRoot\System32\Wbem",
    (Split-Path $uv), (Split-Path $git)
) -join ';'

if (Test-Path $Build) { Remove-Item -Recurse -Force $Build }
New-Item -ItemType Directory $Build | Out-Null

Push-Location $Pkg
try {
    Write-Host '==> Build environment (locked runtime dependencies + PyInstaller)'
    Exec { uv export --frozen --no-dev --no-emit-project --no-hashes -o "$Build\requirements.txt" }
    Exec { uv venv --python 3.12 "$Build\venv" }
    $py = "$Build\venv\Scripts\python.exe"
    Exec { uv pip install --python $py -r "$Build\requirements.txt" "pyinstaller==$PyInstallerVersion" }
    Exec { uv pip install --python $py --no-deps . }
    $Version = (& $py -c 'import mellon; print(mellon.__version__)').Trim()
    Write-Host "    mellon $Version"

    Write-Host '==> Application icon'
    $env:QT_QPA_PLATFORM = 'offscreen'
    $Ico = "$Build\mellon.ico"
    Exec { & $py -c @"
import sys
from importlib.resources import files
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
app = QGuiApplication([])
svg = files('mellon.gui.branding').joinpath('mellon-app-icon-1024.svg').read_bytes()
img = QImage(256, 256, QImage.Format.Format_ARGB32)
img.fill(Qt.GlobalColor.transparent)
p = QPainter(img)
QSvgRenderer(svg).render(p)
p.end()
sys.exit(0 if img.save(sys.argv[1], 'ICO') else 1)
"@ $Ico }
    Remove-Item Env:\QT_QPA_PLATFORM

    Write-Host '==> PyInstaller'
    $env:PYINSTALLER_CONFIG_DIR = "$Build\pyinstaller-config"
    $env:MELLON_ICON = $Ico
    Exec { & "$Build\venv\Scripts\pyinstaller.exe" "$PSScriptRoot\mellon.spec" --distpath "$Build\dist" --workpath "$Build\work" --noconfirm }
    $App = "$Build\dist\Mellon"
    Exec { & "$App\mellon-mcp.exe" --version }

    Write-Host '==> Export a PDF with the frozen MCP server'
    Exec { & $py "$PSScriptRoot\smoke_export.py" "$App\mellon-mcp.exe" "$Root\req-test.bundle" }

    Write-Host '==> Licence + docs'
    Copy-Item "$Pkg\LICENSE", "$PSScriptRoot\THIRD-PARTY-NOTICES.txt", "$Pkg\TEAM.md" $App

    Write-Host '==> Installer'
    Exec { & $Iscc /Q "/DAppVersion=$Version" "/DSourceDir=$App" "/O$Build" "$PSScriptRoot\mellon.iss" }
    Write-Host "Done: $Build\Mellon-Setup-$Version.exe"
}
finally {
    Pop-Location
}
