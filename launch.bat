@echo off
setlocal
cd /d "%~dp0"

if exist "dist\HPDesignJetT630Monitor.exe" (
    start "" "dist\HPDesignJetT630Monitor.exe" %*
    exit /b 0
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "main.py" %*
    exit /b 0
)

if exist ".venv\Scripts\python.exe" (
    start "" ".venv\Scripts\python.exe" "main.py" %*
    exit /b 0
)

where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "main.py" %*
    exit /b 0
)

python "main.py" %*
endlocal
