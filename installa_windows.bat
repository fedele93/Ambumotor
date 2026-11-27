@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
title Installazione Ambumotoneurone (Windows)

set "DIR=%~dp0"
if "%DIR:~-1%"=="\" set "DIR=%DIR:~0,-1%"

echo ==============================================================
echo   INSTALLAZIONE AMBUMOTONEURONE WEB APP - WINDOWS LOCALE
echo ==============================================================
echo Cartella di installazione: %DIR%
echo.

rem 1. Trova Python (preferisce il Python portabile incluso nella cartella)
set "PY_EXE="
if exist "%DIR%\python313\python.exe" (
    set "PY_EXE=%DIR%\python313\python.exe"
    echo [1/4] Trovato Python portabile incluso: !PY_EXE!
) else (
    where python >nul 2>&1
    if !errorlevel! equ 0 (
        set "PY_EXE=python"
        echo [1/4] Trovato Python di sistema.
    ) else (
        echo [ERRORE] Python non trovato e cartella "python313" assente.
        echo Usa il pacchetto completo Ambumotoneurone_Windows_Installer.zip.
        pause
        exit /b 1
    )
)

rem 2. Crea (o ricrea) ambiente virtuale nel percorso di questo PC
echo [2/4] Preparazione ambiente virtuale venv...
if exist "%DIR%\venv" (
    rmdir /s /q "%DIR%\venv"
)
"%PY_EXE%" -m venv "%DIR%\venv"
if errorlevel 1 (
    echo [ERRORE] Impossibile creare l'ambiente virtuale venv.
    pause
    exit /b 1
)

rem 3. Installa i pacchetti - offline se presente la cartella wheels, altrimenti online
echo [3/4] Installazione dipendenze...
if exist "%DIR%\wheels" (
    echo       Modalita' offline rilevata - uso cartella wheels
    "%DIR%\venv\Scripts\python.exe" -m pip install --no-index --find-links="%DIR%\wheels" -r "%DIR%\requirements.txt"
) else (
    echo       Download pacchetti da internet...
    "%DIR%\venv\Scripts\python.exe" -m pip install -r "%DIR%\requirements.txt"
)
if errorlevel 1 (
    echo [ERRORE] Installazione dipendenze fallita.
    pause
    exit /b 1
)

rem 4. Crea il collegamento sul Desktop tramite PowerShell - nessun privilegio Admin richiesto
echo [4/4] Creazione collegamento sul Desktop...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$WshShell = New-Object -ComObject WScript.Shell; $Desktop = [Environment]::GetFolderPath('Desktop'); $Lnk = Join-Path $Desktop 'Ambumotoneurone.lnk'; $Shortcut = $WshShell.CreateShortcut($Lnk); $Shortcut.TargetPath = '%DIR%\avvia_webapp.bat'; $Shortcut.WorkingDirectory = '%DIR%'; $Shortcut.Description = 'Avvia Ambumotoneurone Web App'; $Shortcut.Save(); Write-Host '      Creato:' $Lnk"
if errorlevel 1 (
    echo [AVVISO] Impossibile creare automaticamente il collegamento sul Desktop.
    echo          Puoi comunque avviare il programma con doppio clic su "avvia_webapp.bat".
)

echo.
echo ==============================================================
echo   INSTALLAZIONE COMPLETATA CON SUCCESSO!
echo ==============================================================
echo.
echo Ora puoi avviare Ambumotoneurone:
echo  - dal collegamento "Ambumotoneurone" sul Desktop, oppure
echo  - con doppio clic su "avvia_webapp.bat" in questa cartella.
echo.
echo Al primo avvio il browser ti chiedera' di creare il primo account Admin.
echo.
set /p AVVIA="Vuoi avviare subito Ambumotoneurone? [S/N]: "
if /i "%AVVIA%"=="S" (
    start "" "%DIR%\avvia_webapp.bat"
)
endlocal
