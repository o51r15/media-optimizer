# Builds build\installer\MediaOptimizer-<version>-setup.exe using Python 3.12's
# official PSF-signed embeddable runtime (no unsigned PyInstaller bootloader).
# Needs Python 3.12, Node.js and Inno Setup 6 (winget install --id JRSoftware.InnoSetup).
#   -AppOnly   stop after the program folder; does not need Inno Setup
#   -SkipUi    use the committed web pages instead of building them
#   -Test      build only a setup for trying things out beside an installed app (see installer.iss)
param([switch]$AppOnly, [switch]$SkipUi, [switch]$Test)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$build = Join-Path $root 'build'
$venv = Join-Path $build 'venv'
$python = Join-Path $venv 'Scripts\python.exe'
$embedVersion = '3.12.10'
$embedName = "python-$embedVersion-embed-amd64.zip"
$embedHash = '4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3'
$utf8NoBom = [Text.UTF8Encoding]::new($false)

function Invoke-Checked([string]$What, [scriptblock]$Command) {
    Write-Host "== $What"
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed ($LASTEXITCODE)" }
}

if (-not $AppOnly) {
    $iscc = @((Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $iscc) { throw 'Inno Setup 6 was not found. Install it with: winget install --id JRSoftware.InnoSetup' }
}

New-Item -ItemType Directory -Force $build | Out-Null
if (-not $SkipUi) {
    Push-Location (Join-Path $root 'frontend')
    try {
        Invoke-Checked 'Install web packages' { npm ci }
        Invoke-Checked 'Build web pages' { npm run build }
    } finally { Pop-Location }
}

# Build environment (pip helper only; installed dependencies are copied cleanly into the embedded runtime).
if (-not (Test-Path $python)) { Invoke-Checked 'Create build environment' { python -m venv $venv } }
$pyMinor = (& $python -c 'import sys; print(str(sys.version_info[0]) + chr(46) + str(sys.version_info[1]))').Trim()
if ($pyMinor -ne '3.12') {
    throw "Build Python must be 3.12 to match the embeddable runtime ABI (got '$pyMinor')."
}

# pip leaves a copy of the source here, which could put deleted files into a later build.
$leftover = Join-Path $root 'backend\build'
if (Test-Path $leftover) { Remove-Item -Recurse -Force $leftover }
Invoke-Checked 'Read app version' {
    & $python -m pip install --quiet --disable-pip-version-check --no-deps (Join-Path $root 'backend')
}
if (Test-Path $leftover) { Remove-Item -Recurse -Force $leftover }
$version = (& $python -c 'import mediaopt; print(mediaopt.__version__)').Trim()

# External programs and official embeddable Python zip, each verified against its published SHA-256.
$tools = Join-Path $build 'tools'
New-Item -ItemType Directory -Force $tools | Out-Null
$downloads = @(
    @{ Name = 'dovi_tool'; File = 'dovi_tool-2.3.4-x86_64-pc-windows-msvc.zip'; Url = 'https://github.com/quietvoid/dovi_tool/releases/download/2.3.4/dovi_tool-2.3.4-x86_64-pc-windows-msvc.zip'; Hash = '0D9733D311DFE49F9DCA0C350F7E6D978182673D333C6F07F7365DAF9E6C81EB'; Extract = $true },
    @{ Name = 'hdr10plus_tool'; File = 'hdr10plus_tool-1.7.2-x86_64-pc-windows-msvc.zip'; Url = 'https://github.com/quietvoid/hdr10plus_tool/releases/download/1.7.2/hdr10plus_tool-1.7.2-x86_64-pc-windows-msvc.zip'; Hash = '82B2D560073941B14C6511A431F429E33E134E5CAEFB60D7E8F6F6E6DA8E16BA'; Extract = $true },
    @{ Name = 'python-embed'; File = $embedName; Url = "https://www.python.org/ftp/python/$embedVersion/$embedName"; Hash = $embedHash; Extract = $false }
)
foreach ($t in $downloads) {
    $zip = Join-Path $tools $t.File
    if (-not (Test-Path $zip)) {
        Write-Host "== Download $($t.File)"
        [Net.ServicePointManager]::SecurityProtocol = 'Tls12'
        Invoke-WebRequest -UseBasicParsing $t.Url -OutFile $zip
    }
    if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $t.Hash) {
        throw "$($t.File) does not match its expected SHA-256. Delete $zip and try again."
    }
    if ($t.Extract) {
        Expand-Archive $zip $tools -Force
    }
}

Write-Host '== Assemble PSF-signed embedded runtime'
$appDir = Join-Path $build 'dist\MediaOptimizer'
if (Test-Path $appDir) { Remove-Item -Recurse -Force $appDir }
$pyDir = Join-Path $appDir 'python'
$siteDir = Join-Path $pyDir 'Lib\site-packages'
$binDir = Join-Path $appDir 'bin'
$webDir = Join-Path $appDir 'web'
New-Item -ItemType Directory -Force $pyDir, $siteDir, $binDir | Out-Null

Expand-Archive (Join-Path $tools $embedName) $pyDir -Force

foreach ($exeName in @('python.exe', 'pythonw.exe')) {
    $exePath = Join-Path $pyDir $exeName
    $sig = Get-AuthenticodeSignature $exePath
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notlike '*Python Software Foundation*') {
        throw "$exeName failed PSF signature check: Status=$($sig.Status), Subject=$($sig.SignerCertificate.Subject)"
    }
    Write-Host "Verified signature: $exeName ($($sig.SignerCertificate.Subject))"
}

Invoke-Checked 'Install app and dependencies into embedded runtime' {
    & $python -m pip install --quiet --disable-pip-version-check --no-warn-script-location --upgrade `
        --target $siteDir (Join-Path $root 'backend')
}
if (Test-Path $leftover) { Remove-Item -Recurse -Force $leftover }

# Remove unsigned pip script wrappers and pywin32's unused GUI/service host executables.
foreach ($drop in @((Join-Path $siteDir 'bin'), (Join-Path $siteDir 'win32\pythonservice.exe'), (Join-Path $siteDir 'pythonwin\Pythonwin.exe'))) {
    if (Test-Path $drop) { Remove-Item -Recurse -Force $drop }
}
$unsigned = @()
Get-ChildItem $pyDir -Recurse -Filter '*.exe' | ForEach-Object {
    $sig = Get-AuthenticodeSignature $_.FullName
    if ($sig.Status -ne 'Valid') {
        $unsigned += "$($_.FullName) (Status=$($sig.Status))"
    }
}
if ($unsigned.Count -gt 0) {
    throw "Found unsigned .exe files under embedded runtime:`n$($unsigned -join "`n")"
}

# Place pywin32 runtime DLLs beside python.exe so win32* imports work cleanly without postinstall scripts.
$pywinSys = Join-Path $siteDir 'pywin32_system32'
foreach ($dll in @('pywintypes312.dll', 'pythoncom312.dll')) {
    $srcDll = Join-Path $pywinSys $dll
    if (-not (Test-Path $srcDll)) { throw "Missing expected pywin32 DLL: $srcDll" }
    Copy-Item $srcDll (Join-Path $pyDir $dll) -Force
}

$pth = @(
    'python312.zip',
    '.',
    'Lib\site-packages',
    'Lib\site-packages\win32',
    'Lib\site-packages\win32\lib',
    'Lib\site-packages\Pythonwin',
    'import site'
) -join "`r`n"
[IO.File]::WriteAllText((Join-Path $pyDir 'python312._pth'), "$pth`r`n", $utf8NoBom)

# Static assets, helper tools, optional app key, icon, and packaged-runtime marker.
Copy-Item (Join-Path $root 'frontend\dist') $webDir -Recurse -Force
foreach ($toolExe in @('dovi_tool.exe', 'hdr10plus_tool.exe')) {
    Copy-Item (Join-Path $tools $toolExe) (Join-Path $binDir $toolExe) -Force
}
Get-ChildItem $pyDir -Filter 'vcruntime140*.dll' | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $binDir $_.Name) -Force
}
$keyPath = Join-Path $root 'packaging\opensubtitles.key'
if (Test-Path $keyPath) {
    Copy-Item $keyPath (Join-Path $binDir 'opensubtitles.key') -Force
    Write-Host 'OpenSubtitles app key: included'
} else {
    Write-Host 'OpenSubtitles app key: none (see docs\OPENSUBTITLES.md)'
}
Copy-Item (Join-Path $root 'packaging\mediaopt.ico') (Join-Path $appDir 'mediaopt.ico') -Force
[IO.File]::WriteAllText(
    (Join-Path $appDir 'mediaopt-installed.json'),
    "{`"runtime`":`"embed`",`"python`":`"$embedVersion`"}`n",
    $utf8NoBom
)

# Smoke-test the built embedded runtime directly.
$exe = Join-Path $pyDir 'python.exe'
$reported = (& $exe -m mediaopt --version).Trim()
if ($reported -ne $version) { throw "the built program reports version '$reported' instead of '$version'" }

$smoke = @'
from pathlib import Path
import fastapi, ffsubsync, keyring.backends.Windows, servicemanager, uvicorn
import win32api, win32gui, win32service
import mediaopt.api.app, mediaopt.engines.subsync, mediaopt.service, mediaopt.tray
from mediaopt import config, engines
from mediaopt.engines import subsync

assert config.is_packaged(), "is_packaged() must be True"
root = config.app_root()
assert root is not None and (root / "mediaopt-installed.json").is_file(), "missing marker"
assert config.Settings().web_dir.is_dir(), "web_dir missing"
dovi = engines.find_executable("dovi_tool")
assert dovi and Path(dovi).resolve().is_relative_to((root / "bin").resolve()), f"unexpected dovi_tool: {dovi}"
assert subsync.version(), "ffsubsync version missing"
print("Embedded smoke test OK:", root, dovi, subsync.version())
'@
$smoke | & $exe -
if ($LASTEXITCODE -ne 0) { throw "Embedded runtime smoke test failed ($LASTEXITCODE)" }

Write-Host "Program folder: $appDir"
if ($AppOnly) { return }

if ($Test) {
    Invoke-Checked 'Build the test setup' { & $iscc /Qp '/DTest' "/DAppVersion=$version" (Join-Path $root 'packaging\installer.iss') }
    return
}

Invoke-Checked 'Build the installer' { & $iscc /Qp "/DAppVersion=$version" (Join-Path $root 'packaging\installer.iss') }
$setup = Get-Item (Join-Path $build "installer\MediaOptimizer-$version-setup.exe")
Write-Host ("Installer: {0} ({1:N0} MB)" -f $setup.FullName, ($setup.Length / 1MB))
