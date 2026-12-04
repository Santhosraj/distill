# Install distill-agent on Windows: downloads the release binary, checks its SHA-256, puts it
# in %USERPROFILE%\.distill\bin and adds that folder to your PATH.
#
#   irm https://github.com/Santhosraj/distill/releases/latest/download/install.ps1 | iex
#
# $env:DISTILL_VERSION = "v0.1.0" pins a release; $env:DISTILL_BIN changes the folder;
# $env:DISTILL_DOWNLOAD_URL downloads from your own mirror.
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$repo = "Santhosraj/distill"
$version = if ($env:DISTILL_VERSION) { $env:DISTILL_VERSION } else { "latest" }
$binDir = if ($env:DISTILL_BIN) { $env:DISTILL_BIN } else { Join-Path $HOME ".distill\bin" }
if (-not [Environment]::Is64BitOperatingSystem) { throw "distill-agent needs 64-bit Windows" }

# One x64 build; Windows on Arm runs it through emulation.
$asset = "distill-agent-windows-x86_64.exe"
$base = "https://github.com/$repo/releases/download/$version"
if ($version -eq "latest") { $base = "https://github.com/$repo/releases/latest/download" }
if ($env:DISTILL_DOWNLOAD_URL) { $base = $env:DISTILL_DOWNLOAD_URL.TrimEnd("/") }

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("distill-" + [guid]::NewGuid())
New-Item -ItemType Directory $tmp | Out-Null
try {
    Write-Host "Downloading $asset ($version)"
    Invoke-WebRequest "$base/$asset" -OutFile (Join-Path $tmp $asset) -UseBasicParsing
    Invoke-WebRequest "$base/SHA256SUMS" -OutFile (Join-Path $tmp "SHA256SUMS") -UseBasicParsing
    $line = Get-Content (Join-Path $tmp "SHA256SUMS") |
        Where-Object { $_ -match ("\s\*?" + [regex]::Escape($asset) + "$") } | Select-Object -First 1
    if (-not $line) { throw "$asset is not listed in SHA256SUMS" }
    $expected = ($line -split "\s+")[0]
    $actual = (Get-FileHash (Join-Path $tmp $asset) -Algorithm SHA256).Hash.ToLower()
    if ($expected -ne $actual) { throw "checksum mismatch, not installing" }

    New-Item -ItemType Directory -Force $binDir | Out-Null
    $exe = Join-Path $binDir "distill-agent.exe"
    try { Move-Item -Force (Join-Path $tmp $asset) $exe }
    catch { throw "cannot replace $exe (is distill-agent running? close Claude Code/Desktop and retry): $_" }
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not (("$userPath" -split ";") -contains $binDir)) {
    [Environment]::SetEnvironmentVariable("Path", ("$userPath".TrimEnd(";") + ";" + $binDir).TrimStart(";"), "User")
    $env:Path = "$env:Path;$binDir"
    Write-Host "Added $binDir to your PATH (new terminals pick it up)."
}
Write-Host "Installed $(& $exe --version) to $binDir"
Write-Host "Next: distill-agent login --url <your factory>"
