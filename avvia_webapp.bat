@echo off
chcp 65001 >nul
title Ambumotoneurone — Web App Locale

set "DIR=%~dp0"
set "VENV_PY=%DIR%venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo.
    echo [ATTENZIONE] Ambiente non ancora installato su questo PC.
    echo Esegui prima "installa_windows.bat" con doppio clic.
    echo.
    pause
    exit /b 1
)

cd /d "%DIR%"
"%VENV_PY%" "%DIR%server.py" --apri-browser
if errorlevel 1 (
    echo.
    echo Si e' verificato un errore durante l'avvio. Controlla il file app.log.
    pause
)
