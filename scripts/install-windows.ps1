#requires -Version 5.1
[CmdletBinding()]
param(
    [ValidatePattern('^v[0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[0-9]+)?$')]
    [string]$Version = 'v2.3.2-beta.1',
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'PassPoint'),
    [switch]$NoBrowser,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$arch = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture
if ([Environment]::OSVersion.Platform -ne 'Win32NT' -or $arch -ne 'X64' -or [Environment]::OSVersion.Version.Major -lt 10) {
    throw 'Use Windows 10/11 x64 for this portable package.'
}
$repo = 'lingyuntianzong/passpoint.agent'
$folder = "PassPoint.agent-$Version-Windows-x64"
$zip = "$folder.zip"
$InstallRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallRoot)
$target = Join-Path $InstallRoot $folder
if (Test-Path -LiteralPath $target) {
    throw "Already exists: $target. Use Start-PassPoint.cmd there or choose a different -InstallRoot. No files changed."
}

# The stable-only latest endpoint misses pre-releases. Require one exact published tag.
$headers = @{ 'User-Agent' = 'PassPoint-Windows-Installer'; Accept = 'application/vnd.github+json' }
$release = Invoke-RestMethod -UseBasicParsing -Headers $headers -TimeoutSec 45 -Uri "https://api.github.com/repos/$repo/releases/tags/$Version"
if ($release.draft -ne $false -or !$release.published_at -or $release.tag_name -cne $Version) {
    throw "No published release for $Version."
}
$base = "https://github.com/$repo/releases/download/$Version"
foreach ($name in @('SHA256SUMS', $zip)) {
    $matchesForName = @($release.assets | Where-Object { $_.name -ceq $name -and $_.state -eq 'uploaded' })
    if ($matchesForName.Count -ne 1 -or $matchesForName[0].browser_download_url -cne "$base/$name") {
        throw "Missing or ambiguous official asset: $name"
    }
    if ($name -eq $zip) { $assetDigest = $matchesForName[0].digest }
}

[void][IO.Directory]::CreateDirectory($InstallRoot)
$stage = Join-Path $InstallRoot ('.pp-' + [guid]::NewGuid().ToString('N').Substring(0,12))
[void](New-Item -ItemType Directory -Path $stage -ErrorAction Stop)
try {
    $manifest = Join-Path $stage 'SHA256SUMS'
    $archive = Join-Path $stage 'portable.zip'
    Invoke-WebRequest -UseBasicParsing -Uri "$base/SHA256SUMS" -OutFile $manifest -TimeoutSec 60
    $pattern = '^([0-9a-fA-F]{64}) [ *]' + [regex]::Escape($zip) + '$'
    $lines = @(Get-Content -LiteralPath $manifest | Where-Object { $_ -cmatch $pattern })
    if ($lines.Count -ne 1) { throw "Expected exactly one SHA256SUMS entry for $zip." }
    $expected = $lines[0].Substring(0,64)
    if ($assetDigest -and $assetDigest -ne "sha256:$expected") { throw 'GitHub and SHA256SUMS disagree.' }
    Invoke-WebRequest -UseBasicParsing -Uri "$base/$zip" -OutFile $archive -TimeoutSec 600
    $hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
    if ($hash -ne $expected) { throw "SHA256 mismatch for $zip. Nothing installed." }
    Write-Host "SHA256 OK  $hash"

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $unpacked = Join-Path $stage 'unpacked'
    [IO.Compression.ZipFile]::ExtractToDirectory($archive, $unpacked)
    $package = Join-Path $unpacked $folder
    foreach ($file in @('Start-PassPoint.cmd','app\launch_desktop.py','runtime\python.exe','deps\uvicorn\__init__.py','app\passpoint\web\index.html')) {
        if (!(Test-Path -LiteralPath (Join-Path $package $file) -PathType Leaf)) { throw "Incomplete package: $file" }
    }
    if (Test-Path -LiteralPath (Join-Path $package 'data')) { throw 'Unexpected workspace in package.' }
    # Same-volume rename refuses an existing destination, even if a second installer raced us.
    [IO.Directory]::Move($package, $target)
} finally {
    if ([IO.Path]::GetDirectoryName($stage) -eq $InstallRoot.TrimEnd('\') -and [IO.Path]::GetFileName($stage) -match '^\.pp-[0-9a-f]{12}$') {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}
Write-Host "Installed $Version at $target"
if ($NoStart) { return }

# Launch the bundled desktop entry point on a free loopback port, isolated from inherited settings.
$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
try {
    $listener.Start()
    $port = $listener.LocalEndpoint.Port
} finally { $listener.Stop() }
$url = "http://127.0.0.1:$port"
$start = [Diagnostics.ProcessStartInfo]::new()
$start.FileName = Join-Path $target 'runtime\python.exe'
$start.WorkingDirectory = $target
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.Arguments = '-B -X utf8 app\launch_desktop.py'
if ($NoBrowser) { $start.Arguments += ' --no-browser' }
foreach ($key in @('PASSPOINT_API_KEY','ASTROMETRIC_MODEL_API_KEY','DEEPSEEK_API_KEY','PASSPOINT_BASE_URL','PASSPOINT_MODEL','ASTROMETRIC_MODEL_NAME','ASTROMETRIC_MODEL_BASE_URL','PASSPOINT_DATA_DIR','PASSPOINT_DB_PATH')) {
    $start.EnvironmentVariables.Remove($key)
}
$start.EnvironmentVariables['PASSPOINT_PORT'] = [string]$port
$service = [Diagnostics.Process]::Start($start)
try {
    for ($attempt = 0; $attempt -lt 90; $attempt++) {
        Start-Sleep -Milliseconds 400
        if ($service.HasExited) { throw "Launcher exited with code $($service.ExitCode)." }
        try {
            $ping = Invoke-RestMethod -UseBasicParsing -Uri "$url/ping" -TimeoutSec 2
            $page = Invoke-WebRequest -UseBasicParsing -Uri "$url/" -TimeoutSec 2
        } catch { continue }
        if ($ping.ok -and $ping.status -eq 'Healthy' -and $page.Content -match 'id="consent-overlay"' -and !$service.HasExited) {
            Write-Host "Ready: $url  |  Stop this instance: Stop-Process -Id $($service.Id)"
            return [pscustomobject]@{ Version=$Version; Path=$target; SHA256=$hash; Url=$url; ProcessId=$service.Id }
        }
    }
    throw "No healthy PassPoint page at $url. Retry Start-PassPoint.cmd in $target."
} catch {
    if (!$service.HasExited) { $service.Kill() }
    throw
}
