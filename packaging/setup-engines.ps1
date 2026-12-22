# Makes HandBrakeCLI, FFmpeg and MKVToolNix available to the service. Run by the installer as administrator.
# The service has its own account, so it cannot see programs installed only for one user.
# Keep full distributions in their machine-wide directories, including DLLs.
param([Parameter(Mandatory)][string]$ToolsDir)
$ErrorActionPreference = 'Stop'
$root = [Environment]::GetFolderPath('ProgramFiles')
function Find-ForAllUsers([string]$Name) {
    foreach ($folder in @('HandBrake','HandBrakeCLI','ffmpeg\bin','MKVToolNix','WinGet\Links')) {
        $file = Join-Path $root "$folder\$Name.exe"
        if (Test-Path -LiteralPath $file -PathType Leaf) {
            $target = (Get-Item -LiteralPath $file).Target | Select-Object -First 1
            if ($target) {
                if (-not [IO.Path]::IsPathRooted($target)) {
                    $target = Join-Path (Split-Path -Parent $file) $target
                }
                $target = [IO.Path]::GetFullPath($target)
                if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { continue }
                if (-not $target.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) { continue }
                $file = $target
            }
            return $file
        }
    }
}
function Find-PackageManager {
    if (-not (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue)) { return }
    $pkg = Get-AppxPackage -AllUsers -Name Microsoft.DesktopAppInstaller -ErrorAction SilentlyContinue |
        Where-Object { $_.PackageFamilyName -eq 'Microsoft.DesktopAppInstaller_8wekyb3d8bbwe' } |
        Select-Object -First 1
    if ($pkg -and $pkg.InstallLocation.StartsWith("$root\WindowsApps\", [StringComparison]::OrdinalIgnoreCase)) {
        $file = Join-Path $pkg.InstallLocation 'winget.exe'
        if (Test-Path -LiteralPath $file -PathType Leaf) { return $file }
    }
}
$manager = Find-PackageManager

$failed = $false
foreach ($engine in @(
        @{ Id = 'HandBrake.HandBrake.CLI'; Files = @('HandBrakeCLI') },
        @{ Id = 'Gyan.FFmpeg'; Files = @('ffmpeg', 'ffprobe') },
        # Only needed to keep Dolby Vision and HDR10+ with a graphics card, so the app works without it.
        @{ Id = 'MoritzBunkus.MKVToolNix'; Files = @('mkvmerge', 'mkvpropedit'); Optional = $true })) {
    $missing = @($engine.Files | Where-Object {
            if (Find-ForAllUsers $_) { $false } else { $true } })
    if (-not $missing) { Write-Output "$($engine.Id): found"; continue }
    if ($manager) {
        & $manager install --id $engine.Id --exact --source winget --scope machine --silent --disable-interactivity --accept-source-agreements --accept-package-agreements
        if ($LASTEXITCODE -eq 0) { Write-Output "$($engine.Id): installed"; continue }
    }
    Write-Output "$($engine.Id): could not be installed"
    if (-not $engine.Optional) { $failed = $true }
}
if ($failed) { exit 1 }
