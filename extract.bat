@echo off
REM Drag a PO PDF onto this file. The script auto-picks the matching customer
REM template and appends a row to output.xlsx.

setlocal

if "%~1"=="" (
    echo Drag a PO PDF onto this file, or run:
    echo     extract.bat "Customer PO.pdf"
    pause
    exit /b 1
)

set "PDF=%~1"
set "TPLDIR=%~dp0templates"
set "XLSX=%~dp0output.xlsx"
set "EXE=%~dp0_internals\extract.exe"

if not exist "%EXE%" (
    echo ERROR: _internals\extract.exe not found. The project may be incomplete.
    pause
    exit /b 1
)

if not exist "%TPLDIR%" (
    echo.
    echo ERROR: no templates folder yet. Drag a marked-up PDF onto build_template.bat first.
    pause
    exit /b 1
)

"%EXE%" "%PDF%" "%TPLDIR%" "%XLSX%"
if errorlevel 1 (
    echo.
    echo Extraction failed. See messages above.
    pause
    exit /b 1
)

echo.
pause
