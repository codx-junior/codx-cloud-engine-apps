# Playwright Desktop outbound connector for Windows PowerShell.
# Browser mode: irm https://your-app/scripts/connect.ps1 | iex
# Proxy mode:   irm "https://your-app/scripts/connect.ps1?mode=proxy" | iex
$ErrorActionPreference = "Stop"

$AppUrl = __APP_URL__
$Mode = "__MODE__"

function Find-Python3 {
    $candidates = @(
        @{ Name = "py"; Prefix = @("-3") },
        @{ Name = "python3"; Prefix = @() },
        @{ Name = "python"; Prefix = @() }
    )
    foreach ($candidate in $candidates) {
        $command = Get-Command $candidate.Name -ErrorAction SilentlyContinue
        if (-not $command) { continue }
        try {
            & $command.Source @($candidate.Prefix) -c "import sys; raise SystemExit(0 if sys.version_info[0] >= 3 else 1)" *> $null
            if ($LASTEXITCODE -eq 0) {
                return @{ Path = $command.Source; Prefix = $candidate.Prefix }
            }
        } catch {
        }
    }
    return $null
}

$python = Find-Python3
if (-not $python) {
    Write-Host "Python 3 is required by the Playwright Desktop connector." -ForegroundColor Yellow
    Write-Host "Install it with: winget install -e --id Python.Python.3.12"
    Write-Host "or download it from https://www.python.org/downloads/ and run this command again."
    return
}

$tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("pwdesk-connect-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tempDir | Out-Null
try {
    $client = Join-Path $tempDir "connect.py"
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "$AppUrl/scripts/connect.py" -OutFile $client
    } catch {
        Write-Host "Could not download the connector client from $AppUrl." -ForegroundColor Red
        Write-Host $_.Exception.Message
        return
    }
    & $python.Path @($python.Prefix) $client --app-url $AppUrl --mode $Mode
} finally {
    Remove-Item -Recurse -Force $tempDir -ErrorAction SilentlyContinue
}
