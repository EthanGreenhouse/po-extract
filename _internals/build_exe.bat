@echo off
REM Developer-only: rebuild the .exe files after editing build_template.py / extract.py.
REM Run from this _internals folder. Outputs land back here.

setlocal

if "%PY%"=="" set "PY=python"
echo Using interpreter: %PY%
%PY% --version || goto :error

echo.
echo Upgrading pip...
%PY% -m pip install --upgrade pip || goto :error

echo.
echo Installing dependencies...
%PY% -m pip install -r requirements.txt || goto :error

set "DIST=%~dp0_build_tmp\dist"
set "WORK=%~dp0_build_tmp\build"

echo.
echo Building build_template.exe ...
%PY% -m PyInstaller --noconfirm --onefile --console ^
    --distpath "%DIST%" --workpath "%WORK%" --specpath "%~dp0_build_tmp" ^
    --collect-all rapidocr_onnxruntime ^
    --collect-all onnxruntime ^
    --collect-all fitz ^
    build_template.py || goto :error

echo.
echo Building extract.exe ...
%PY% -m PyInstaller --noconfirm --onefile --console ^
    --distpath "%DIST%" --workpath "%WORK%" --specpath "%~dp0_build_tmp" ^
    --collect-all rapidocr_onnxruntime ^
    --collect-all onnxruntime ^
    --collect-all fitz ^
    extract.py || goto :error

echo.
echo Moving executables into _internals ...
move /Y "%DIST%\build_template.exe" "%~dp0build_template.exe" >nul
move /Y "%DIST%\extract.exe" "%~dp0extract.exe" >nul
rmdir /s /q "%~dp0_build_tmp"

echo Done.
exit /b 0

:error
echo.
echo Build failed.
exit /b 1
