@echo off
title Warehouse-001 - Sonnet (close this window to stop)
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% app.py serve --open
if errorlevel 1 pause
