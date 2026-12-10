@echo off
chcp 65001 >nul
echo 正在停止端口 8765 上的会议 AI 本地后台服务...
powershell -NoProfile -Command "$conns = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue; if (-not $conns) { Write-Host '当前没有运行中的会议 AI 后台服务。'; exit 0 }; $pids = $conns | Select-Object -ExpandProperty OwningProcess -Unique; foreach ($p in $pids) { try { Stop-Process -Id $p -Force; Write-Host ('已停止进程 PID=' + $p) } catch { Write-Host ('停止失败 PID=' + $p) } }"
timeout /t 2 >nul
