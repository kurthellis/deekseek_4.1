@echo off
setlocal
cd /d "%~dp0"
set "PY="
py -3 -c "" >nul 2>nul && set "PY=py"
for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY (
  echo Python 3.10 or newer was not found on PATH.
  echo Install Python 3.12 from python.org and run this launcher again.
  pause
  exit /b 1
)
"%PY%" -m app.launcher %*
if errorlevel 1 pause
