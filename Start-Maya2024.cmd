@echo off
setlocal
set "RZ_MAYA_EXE="
for /f "tokens=2,*" %%A in ('reg query "HKLM\SOFTWARE\Autodesk\Maya\2024\Setup\InstallPath" /v MAYA_INSTALL_LOCATION 2^>nul') do if "%%A"=="REG_SZ" set "RZ_MAYA_EXE=%%B\bin\maya.exe"
if not exist "%RZ_MAYA_EXE%" set "RZ_MAYA_EXE=%ProgramFiles%\Autodesk\Maya2024\bin\maya.exe"
if not exist "%RZ_MAYA_EXE%" (
    echo Maya 2024 was not found. Open Maya and drag Install_RizomMaya.py into the viewport.
    pause
    exit /b 1
)
set "MAYA_MODULE_PATH=%~dp0;%MAYA_MODULE_PATH%"
start "" "%RZ_MAYA_EXE%" -script "%~dp0RizomMaya\scripts\openRizomMaya.mel"
