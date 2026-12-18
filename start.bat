@echo off
chcp 65001 >nul
cd /d "%~dp0"
REM 옵션 예: start.bat --port 9000 --password 1234
where python >nul 2>nul && (python server.py %*) || (py server.py %*)
pause
