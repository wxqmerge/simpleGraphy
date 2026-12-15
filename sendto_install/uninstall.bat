@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "BIN_DIR=%USERPROFILE%\bin"
set "SENDTO=%APPDATA%\Microsoft\Windows\SendTo"

REM ============================================================
REM  uninstall.bat
REM
REM  Removes what install.exe installed into %USERPROFILE%\bin and
REM  into the SendTo folder. Touches nothing else: no photos, no
REM  galleries, nothing in the folder this came from.
REM
REM  HOW TO RUN
REM    Double-click this file            Asks, then removes
REM    uninstall.bat                     ... same
REM    uninstall.bat -y                  Remove without asking
REM    uninstall.bat -exiftool           ... and remove ExifTool too
REM    uninstall.bat -h                  Show this help
REM
REM  WHAT IT REMOVES
REM    - the seven app .bat files, from bin and from SendTo
REM    - rename_dates.ps1, make_date_folders.ps1, make_pan.ps1,
REM      name_albums.ps1
REM    - the bin\slideshow and bin\random folders (the app exes)
REM    - ExifTool only with -exiftool, since other tools may use it
REM
REM  The uninstaller leaves itself in place - delete uninstall.bat
REM  afterwards if you want bin empty.
REM ============================================================

set "ASK=1"
set "GOEXIFTOOL=0"

REM --- Parse arguments ---
:parse
if "%~1"=="" goto ready
if /I "%~1"=="-h" goto help
if /I "%~1"=="-?" goto help
if /I "%~1"=="/?" goto help
if /I "%~1"=="--help" goto help
if /I "%~1"=="-y" ( set "ASK=" & shift & goto parse )
if /I "%~1"=="--yes" ( set "ASK=" & shift & goto parse )
if /I "%~1"=="-exiftool" ( set "GOEXIFTOOL=1" & shift & goto parse )
echo Unknown option: "%~1"
echo Run "uninstall.bat -h" for usage.
goto end

REM --- Show help ---
:help
echo Usage: uninstall.bat [options]
echo.
echo   (no args)      Remove the installed apps after asking
echo   -y, --yes      Remove without asking
echo   -exiftool      Also remove exiftool.exe and exiftool_files
echo   -h, -?, /?     Show this help
echo.
echo Removes the simpleGraphy SendTo apps from %BIN_DIR%
echo and from %SENDTO%.
goto end

:ready
set /a DELN=0
set /a SKIPN=0

if "%ASK%"=="1" (
    echo Removes the simpleGraphy SendTo apps from:
    echo     %BIN_DIR%
    echo     %SENDTO%
    echo.
    echo ExifTool is kept unless you pass -exiftool.
    echo.
    set /p "CONFIRM=Continue? [y/N] "
    if /I not "!CONFIRM!"=="y" (
        echo Aborted.
        goto end
    )
    echo.
)

REM --- App wrappers: bin + SendTo ---
for %%A in (rename_dates make_date_folders move_jpg make_pan name_albums slideshow random) do (
    call :del "%BIN_DIR%\%%A.bat"
    call :del "%SENDTO%\%%A.bat"
)

REM --- Helper scripts: bin only ---
for %%H in (rename_dates make_date_folders make_pan name_albums) do call :del "%BIN_DIR%\%%H.ps1"

REM --- App folders: bin only ---
call :rmdir "%BIN_DIR%\slideshow"
call :rmdir "%BIN_DIR%\random"

REM --- ExifTool: opt-in ---
if "%GOEXIFTOOL%"=="1" (
    call :del "%BIN_DIR%\exiftool.exe"
    call :rmdir "%BIN_DIR%\exiftool_files"
) else if exist "%BIN_DIR%\exiftool.exe" (
    echo KEEP %BIN_DIR%\exiftool.exe   pass -exiftool to remove it too
)

echo.
echo Done. Removed: !DELN!   Not present: !SKIPN!
if defined ASK pause

:end
endlocal
goto :eof

REM --- delete one file, report it ---
:del
if not exist %1 (
    set /a SKIPN+=1
    goto :eof
)
del /f /q %1 2>nul
if errorlevel 1 (
    echo FAIL %~1
    set /a SKIPN+=1
    goto :eof
)
echo DEL   %~1
set /a DELN+=1
goto :eof

REM --- delete one folder tree, report it ---
:rmdir
if not exist %1 (
    set /a SKIPN+=1
    goto :eof
)
rd /s /q %1 2>nul
if errorlevel 1 (
    echo FAIL  %~1
    set /a SKIPN+=1
    goto :eof
)
echo RMDIR %~1
set /a DELN+=1
goto :eof
