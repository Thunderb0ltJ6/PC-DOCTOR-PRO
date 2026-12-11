@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Building PC Doctor Pro
set "LOG=%~dp0build_log.txt"
echo Build started %date% %time% > "%LOG%"
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY goto :nopython
echo Using:
%PY% --version
echo.
echo [1/4] Installing required packages (needs internet, about 1 minute)...
%PY% -m pip install --upgrade pip >> "%LOG%" 2>&1
%PY% -m pip install -r requirements.txt pyinstaller pillow >> "%LOG%" 2>&1
if errorlevel 1 goto :fail
echo [2/4] Creating the logo...
%PY% tools\make_logo.py >> "%LOG%" 2>&1
if errorlevel 1 goto :fail
set "OUT=dist\PCDoctorPro\PCDoctorPro.exe"
echo [3/4] Building the program folder (1-3 minutes, please wait)...
%PY% -m PyInstaller --noconfirm --clean --onedir --windowed --name PCDoctorPro --icon assets\pcdoctor.ico --add-data "assets;assets" main.py >> "%LOG%" 2>&1
if errorlevel 1 goto :fail
if not exist "%OUT%" goto :missing

echo [4/4] Self-tests (information only - they never stop the build)...
%PY% -m unittest discover -s tests >> "%LOG%" 2>&1
if errorlevel 1 ( echo     Some self-tests reported a problem. See build_log.txt. The program was still built. ) else ( echo     All self-tests passed. )
echo.
echo ================================================================
echo  SUCCESS
echo  Your program is here:  %cd%\%OUT%
echo  (If you cannot see ".exe", in File Explorer choose View ^> Show ^> File name extensions)
echo ================================================================
start "" explorer /select,"%cd%\%OUT%"
pause
exit /b 0

:nopython
echo.
echo Python was not found. Install Python 3.10 or newer from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during setup. Then run this file again.
pause
exit /b 1

:missing
echo.
echo ================================================================
echo  The build finished but %OUT% is NOT there.
echo  Windows Security (Defender) very probably removed it as a false alarm,
echo  which happens with unsigned programs made by PyInstaller.
echo  1. Open Windows Security ^> Virus ^& threat protection ^> Protection history
echo  2. Find "PCDoctorPro" ^> Actions ^> Restore  (or add this folder as an exclusion)
echo  3. Or run build_folder.bat, which is flagged less often.
echo  4. Or use RUN_PCDoctorPro.bat - it starts the program without an .exe.
echo ================================================================
pause
exit /b 1

:fail
echo.
echo ================================================================
echo  BUILD FAILED. The last lines of the log are shown below.
echo  The complete log is saved in: %LOG%
echo ================================================================
powershell -NoProfile -Command "Get-Content -Tail 25 -LiteralPath '%LOG%'"
pause
exit /b 1
