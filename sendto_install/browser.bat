@echo off
setlocal
set "BIN_DIR=%USERPROFILE%\bin"
set "SCRIPT_DIR=%~dp0"
REM Find browser.exe: %USERPROFILE%\bin\browser, then next to this .bat, then repo dist (next to or above this .bat)
set "EXE=%BIN_DIR%\browser\browser.exe"
if not exist "%EXE%" set "EXE=%SCRIPT_DIR%browser.exe"
if not exist "%EXE%" set "EXE=%SCRIPT_DIR%browser\dist\browser.exe"
if not exist "%EXE%" set "EXE=%SCRIPT_DIR%..\browser\dist\browser.exe"

REM ============================================================
REM  browser.bat
REM
REM  Opens the Browser app on a folder: subdir cards + photo grid,
REM  with Slideshow / Random / Map buttons. Esc from a show returns
REM  to the grid.
REM
REM  HOW TO RUN
REM    Double-click this file           Folder picker opens
REM    browser.bat                      Folder picker opens
REM    browser.bat "C:\MyPhotos"        Browse that folder
REM    Drag a FOLDER onto this file     Browse that folder
REM    Drag a FILE onto this file       Browse the file's folder
REM    browser.bat -h                   Show this help
REM
REM  INSTALL
REM    Run install.exe to place this file in %USERPROFILE%\bin and
REM    shell:sendto, and the app under %USERPROFILE%\bin\browser.
REM    Then: right-click a folder > Send to > browser.bat
REM ============================================================

REM --- Parse arguments ---
set "TARGET="
:parse
if "%~1"=="" goto run
if /I "%~1"=="-h" goto help
if /I "%~1"=="-?" goto help
if /I "%~1"=="/?" goto help
if /I "%~1"=="--help" goto help
if not defined TARGET (
    set "TARGET=%~1"
    shift
    goto parse
)
shift
goto parse

REM --- Show help ---
:help
echo Usage: browser.bat [folder] [options]
echo.
echo   (no args)            Open the native folder picker
echo   folder               Browse the given folder
echo   -h, -?, /?, --help  Show this help
echo.
echo The browser shows subdir cards and a photo grid, with Slideshow,
echo Random and Map buttons. Esc from a show returns to the grid.
echo.
echo Browser app (%USERPROFILE%\bin\browser\browser.exe).
echo Drop a folder (or a file, to use its folder) onto this .bat, or
echo right-click a folder and Send to browser.bat.
goto end

REM --- Run ---
:run
if not exist "%EXE%" (
    echo ERROR: browser.exe not found.
    echo   Looked in: %BIN_DIR%\browser
    echo              %SCRIPT_DIR%browser.exe
    echo              %SCRIPT_DIR%browser\dist
    echo              %SCRIPT_DIR%..\browser\dist
    echo Run sendto_install\install.exe first, or build the app.
    goto end
)

REM No target -> let the app show its own folder picker
if not defined TARGET (
    start "" "%EXE%"
    goto end
)

if exist "%TARGET%\" set "FOLDER=%TARGET%"
if exist "%TARGET%" if not defined FOLDER for %%I in ("%TARGET%") do set "FOLDER=%%~dpI"
if not defined FOLDER (
    echo ERROR: Not found: "%TARGET%"
    goto end
)
if "%FOLDER:~-1%"=="\" set "FOLDER=%FOLDER:~0,-1""

echo Browsing: "%FOLDER%"
start "" "%EXE%" "%FOLDER%"

:end
endlocal
