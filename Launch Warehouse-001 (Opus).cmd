@echo off
rem Warehouse-001 (Claude Opus): one-click launcher. Starts the local server on port 9764 and opens the browser.
rem Optional: pass --workspace live to use your working data instead of the demo fixture.
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.11+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
title Warehouse-001 - Claude Opus (port 9764)
python -m warehouse %*
if errorlevel 1 pause
