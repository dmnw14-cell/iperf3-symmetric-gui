$ErrorActionPreference = "Stop"

$urls = @(
  "https://files.budman.pw/iperf3.17.1_64.zip",
  "https://iperf.fr/download/windows/iperf-3.1.3-win64.zip"
)

$downloaded = $false
foreach ($url in $urls) {
  try {
    Invoke-WebRequest -Uri $url -OutFile "iperf3.zip" -UseBasicParsing
    $downloaded = $true
    break
  } catch {
    Write-Warning "Failed $url : $_"
  }
}

if (-not $downloaded) {
  throw "Could not download Windows iperf3 zip"
}

Expand-Archive -Path "iperf3.zip" -DestinationPath "bin_win" -Force

$exe = Get-ChildItem -Path "bin_win" -Filter "iperf3.exe" -Recurse | Select-Object -First 1
if (-not $exe) {
  throw "iperf3.exe not found in archive"
}
Copy-Item -Path $exe.FullName -Destination "app/iperf3.exe" -Force

$dll = Get-ChildItem -Path "bin_win" -Filter "cygwin1.dll" -Recurse | Select-Object -First 1
if ($dll) {
  Copy-Item -Path $dll.FullName -Destination "app/cygwin1.dll" -Force
}

$pyArgs = @(
  "--onefile", "--noconsole",
  "--icon", "app/ico.ico",
  "--add-data", "app/index.html;.",
  "--add-data", "app/ico.png;.",
  "--add-binary", "app/iperf3.exe;.",
  "--name", "iperf3-symmetric-gui-win64"
)

if (Test-Path "app/cygwin1.dll") {
  $pyArgs += @("--add-binary", "app/cygwin1.dll;.")
}

$pyArgs += "app/main.py"
pyinstaller @pyArgs
