@echo off
REM Drag a marked-up PDF onto this file. You'll be prompted for the customer name.
REM Output saved to templates\<customer>\ next to this .bat.

setlocal

if "%~1"=="" (
    echo Drag a marked-up PDF onto this file, or run:
    echo     build_template.bat "Marked up Customer PO.pdf"
    pause
    exit /b 1
)

set "PDF=%~1"
set "TPLDIR=%~dp0templates"
set "EXE=%~dp0_internals\build_template.exe"

if not exist "%EXE%" (
    echo ERROR: _internals\build_template.exe not found. The project may be incomplete.
    pause
    exit /b 1
)

if not exist "%TPLDIR%" mkdir "%TPLDIR%"

"%EXE%" "%PDF%" "%TPLDIR%"
if errorlevel 1 (
    echo.
    echo Template build failed. See messages above.
    pause
    exit /b 1
)

echo.
pause
