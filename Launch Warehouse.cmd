@echo off
setlocal
cd /d "%~dp0"
set "WAREHOUSE_BROWSER_FLAG=--open"
if "%WAREHOUSE_NO_BROWSER%"=="1" set "WAREHOUSE_BROWSER_FLAG="
where py.exe >nul 2>nul
if errorlevel 1 (
    python -m warehouse %WAREHOUSE_BROWSER_FLAG% %*
) else (
    py -3 -m warehouse %WAREHOUSE_BROWSER_FLAG% %*
)
if errorlevel 1 (
    echo.
    echo Warehouse could not start. Check the error above.
    if not "%WAREHOUSE_NO_BROWSER%"=="1" pause
    exit /b 1
)
