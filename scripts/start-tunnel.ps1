# Sobe a API do DESKMID localmente e publica pela internet (Cloudflare Quick Tunnel).
# Uso:  powershell -ExecutionPolicy Bypass -File scripts\start-tunnel.ps1
#
# Requisitos: Python com as deps do projeto, ffmpeg e cloudflared no PATH.
#   winget install --id Cloudflare.cloudflared -e
#
# O script atualiza docs\api.json com a URL publica e mostra o endereco do Pages.

param(
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$tmp = Join-Path $env:TEMP 'deskmid'
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

$cf = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $cf) {
    $cf = 'C:\Program Files (x86)\cloudflared\cloudflared.exe'
}
if (-not (Test-Path $cf)) {
    Write-Host 'cloudflared nao encontrado. Instale com:' -ForegroundColor Yellow
    Write-Host '  winget install --id Cloudflare.cloudflared -e' -ForegroundColor Yellow
    exit 1
}

$env:ENABLE_BROWSER_ENGINE = '1'
if (-not $env:CHROMIUM_PATH) {
    $guess = Get-ChildItem "$env:LOCALAPPDATA\ms-playwright" -Directory -Filter 'chromium-*' -ErrorAction SilentlyContinue |
        ForEach-Object { Join-Path $_.FullName 'chrome-win64\chrome.exe' } |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($guess) { $env:CHROMIUM_PATH = $guess }
}
$env:DATA_DIR = Join-Path $tmp 'data'

$api = Start-Process -FilePath 'python' -ArgumentList '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', "--port", $Port `
    -WorkingDirectory $root -WindowStyle Hidden -PassThru
Write-Host ('API iniciada (pid ' + $api.Id + ') em http://127.0.0.1:' + $Port)

$cfErr = Join-Path $tmp 'cloudflared.log'
$cfOut = Join-Path $tmp 'cloudflared.out.log'
Remove-Item $cfErr, $cfOut -ErrorAction SilentlyContinue
$tun = Start-Process -FilePath $cf -ArgumentList 'tunnel', '--url', "http://127.0.0.1:$Port", '--no-autoupdate' `
    -RedirectStandardOutput $cfOut -RedirectStandardError $cfErr -WindowStyle Hidden -PassThru
Write-Host ('Tunel iniciado (pid ' + $tun.Id + '), aguardando URL...')

$url = ''
for ($i = 0; $i -lt 30 -and -not $url; $i++) {
    Start-Sleep -Seconds 2
    $txt = (Get-Content $cfErr -Raw -ErrorAction SilentlyContinue)
    if ($txt -match 'https://[a-z0-9\-]+\.trycloudflare\.com') { $url = $Matches[0] }
}

if (-not $url) {
    Write-Host 'Nao foi possivel obter a URL do tunel. Veja ' $cfErr -ForegroundColor Red
    exit 1
}

$json = @{ api = $url } | ConvertTo-Json
Set-Content -Path (Join-Path $root 'docs\api.json') -Value $json -Encoding utf8

Write-Host ''
Write-Host 'DESKMID no ar:' -ForegroundColor Green
Write-Host ('  API publica : ' + $url) -ForegroundColor Green
Write-Host ('  API local   : http://127.0.0.1:' + $Port)
Write-Host ('  Pages       : https://poolmix14.github.io/deskmid/')
Write-Host ''
Write-Host 'Para publicar a nova URL no Pages (a UI le docs\api.json):'
Write-Host '  git add docs\api.json; git commit -m "chore: atualizar URL da API"; git push'
Write-Host ''
Write-Host 'Ctrl+C encerra este script; os processos seguem em segundo plano.'
while ($true) { Start-Sleep -Seconds 3600 }