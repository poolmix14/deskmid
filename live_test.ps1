$ErrorActionPreference = 'Stop'
$root = 'F:\KRAKEN\VIDEO-DOWNLOADER-WEB'
$env:DATA_DIR = "$root\data"
$env:CHROMIUM_PATH = 'C:\Users\paulo\AppData\Local\ms-playwright\chromium-1255\chrome-win64\chrome.exe'
$env:ENABLE_BROWSER_ENGINE = '1'
$env:JOB_TTL_MIN = '30'

$log = "$root\server.log"
$err = "$root\server.err"
$p = Start-Process -FilePath 'C:\Python314\python.exe' `
  -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8077','--log-level','warning' `
  -WorkingDirectory $root -WindowStyle Hidden -PassThru `
  -RedirectStandardOutput $log -RedirectStandardError $err

function Wait-Health {
  for ($i = 0; $i -lt 40; $i++) {
    try {
      $h = Invoke-RestMethod -Uri 'http://127.0.0.1:8077/api/health' -TimeoutSec 3
      if ($h.status -eq 'ok') { return $true }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  return $false
}

function Run-Job([string]$url, [string]$label) {
  Write-Output ""
  Write-Output "=== $label ==="
  Write-Output "url: $url"
  $body = @{ url = $url; mode = 'max' } | ConvertTo-Json
  $job = Invoke-RestMethod -Uri 'http://127.0.0.1:8077/api/jobs' -Method Post -Body $body -ContentType 'application/json'
  Write-Output "job: $($job.id)"
  for ($i = 0; $i -lt 120; $i++) {
    Start-Sleep -Seconds 2
    $st = Invoke-RestMethod -Uri "http://127.0.0.1:8077/api/jobs/$($job.id)"
    Write-Output ("  [{0,3}%] {1} | engine={2} | {3}" -f $st.progress, $st.phase, $st.engine, $st.quality)
    if ($st.status -eq 'done' -or $st.status -eq 'error') {
      Write-Output "status: $($st.status)"
      if ($st.status -eq 'done') {
        Write-Output "titulo: $($st.title)"
        Write-Output "arquivo: $($st.filename) ($($st.filesize) bytes)"
        $dest = "C:\Users\paulo\AppData\Local\Temp\opencode\vidtest\web-$label.mp4"
        Invoke-WebRequest -Uri "http://127.0.0.1:8077/api/jobs/$($job.id)/file" -OutFile $dest -TimeoutSec 180
        $fi = Get-Item $dest
        Write-Output "baixado pelo HTTP: $($fi.FullName) ($($fi.Length) bytes)"
      } else {
        Write-Output "erro: $($st.error)"
        Write-Output ($st.log -join "`n")
      }
      return
    }
  }
  Write-Output "TIMEOUT"
}

try {
  if (-not (Wait-Health)) { Write-Output 'servidor nao subiu'; Get-Content $err -Tail 30; exit 1 }
  Write-Output "servidor OK"
  Write-Output ((Invoke-RestMethod 'http://127.0.0.1:8077/api/engines').engines | ConvertTo-Json -Depth 4)

  Run-Job 'https://www.youtube.com/watch?v=jNQXAC9IVRw' 'youtube'
  Run-Job 'https://www.facebook.com/watch?v=1366992097361674/reels/' 'facebook'
} finally {
  Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
}