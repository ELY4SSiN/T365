@echo off
setlocal
cd /d "%~dp0"

set "PYEXE=python"
if exist ".venv\Scripts\python.exe" set "PYEXE=.venv\Scripts\python.exe"

echo Building standalone Windows executable with PyInstaller...
"%PYEXE%" -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --windowed ^
  --name "HPDesignJetT630Monitor" ^
  --paths ".venv\Lib\site-packages\win32" ^
  --paths ".venv\Lib\site-packages\win32\lib" ^
  --hidden-import "win32print" ^
  --hidden-import "pywintypes" ^
  --hidden-import "win32timezone" ^
  --hidden-import "qrcode" ^
  --exclude-module "PySide6.QtWebEngineCore" ^
  --exclude-module "PySide6.QtWebEngineWidgets" ^
  --exclude-module "PySide6.QtWebEngineQuick" ^
  --exclude-module "PySide6.QtWebChannel" ^
  --exclude-module "PySide6.QtQuick" ^
  --exclude-module "PySide6.QtQuickWidgets" ^
  --exclude-module "PySide6.QtQml" ^
  --exclude-module "PySide6.QtPdf" ^
  --exclude-module "PySide6.QtPdfWidgets" ^
  --exclude-module "PySide6.Qt3DCore" ^
  --exclude-module "PySide6.Qt3DRender" ^
  --exclude-module "PySide6.QtMultimedia" ^
  --exclude-module "PySide6.QtMultimediaWidgets" ^
  --exclude-module "PySide6.QtCharts" ^
  --exclude-module "PySide6.QtDataVisualization" ^
  --exclude-module "PySide6.QtGraphs" ^
  --exclude-module "PySide6.QtPositioning" ^
  --exclude-module "PySide6.QtLocation" ^
  --exclude-module "PySide6.QtSensors" ^
  --exclude-module "PySide6.QtBluetooth" ^
  --exclude-module "PySide6.QtNfc" ^
  --exclude-module "PySide6.QtSql" ^
  --exclude-module "PySide6.QtDesigner" ^
  --exclude-module "PySide6.QtHelp" ^
  --exclude-module "PySide6.QtOpenGL" ^
  --exclude-module "PySide6.QtOpenGLWidgets" ^
  --exclude-module "PySide6.QtSvg" ^
  --exclude-module "PySide6.QtSvgWidgets" ^
  --exclude-module "PySide6.QtTest" ^
  --exclude-module "tkinter" ^
  --exclude-module "unittest" ^
  main.py

if %errorlevel% neq 0 (
    echo Build failed!
    exit /b %errorlevel%
)

echo.
echo Build succeeded: %~dp0dist\HPDesignJetT630Monitor.exe
endlocal
