Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)

psCmd = "powershell -NoProfile -WindowStyle Hidden -Command """ & _
  "$base = '" & Replace(baseDir, "'", "''") & "'; " & _
  "$url = 'http://127.0.0.1:8765'; " & _
  "$alive = $false; " & _
  "try { $r = Invoke-WebRequest -Uri ($url + '/api/health') -UseBasicParsing -TimeoutSec 1; if ($r.StatusCode -eq 200) { $alive = $true } } catch {}; " & _
  "if (-not $alive) { " & _
  "  $uv = Join-Path $base 'backend\.venv\Scripts\uvicorn.exe'; " & _
  "  $wd = Join-Path $base 'backend'; " & _
  "  Start-Process -FilePath $uv -ArgumentList @('app.main:app','--host','127.0.0.1','--port','8765') -WorkingDirectory $wd -WindowStyle Hidden; " & _
  "  for ($i=0; $i -lt 80; $i++) { try { $r = Invoke-WebRequest -Uri ($url + '/api/health') -UseBasicParsing -TimeoutSec 1; if ($r.StatusCode -eq 200) { break } } catch {}; Start-Sleep -Milliseconds 300 } " & _
  "}; " & _
  "$browser = (Get-Command msedge.exe -ErrorAction SilentlyContinue).Source; " & _
  "if (-not $browser -and (Test-Path 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')) { $browser = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' }; " & _
  "if (-not $browser -and (Test-Path 'C:\Program Files\Microsoft\Edge\Application\msedge.exe')) { $browser = 'C:\Program Files\Microsoft\Edge\Application\msedge.exe' }; " & _
  "if (-not $browser -and (Test-Path 'C:\Program Files\Google\Chrome\Application\chrome.exe')) { $browser = 'C:\Program Files\Google\Chrome\Application\chrome.exe' }; " & _
  "if ($browser) { Start-Process $browser -ArgumentList @('--app=' + $url, '--window-size=1440,860') } else { Start-Process $url }"""

shell.Run psCmd, 0, False
