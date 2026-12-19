@echo off
REM cleanup_all.bat - run cleanup_gallery.py over every www_* gallery dir.
REM
REM Usage (preview is the default - nothing is deleted without --apply):
REM   cleanup_all.bat                           preview all sites
REM   cleanup_all.bat --dry-run                 preview (explicit)
REM   cleanup_all.bat --apply                   actually clean all sites
REM   cleanup_all.bat --base D:\www             scan another base dir
REM   cleanup_all.bat --only www_misc           just one
REM   cleanup_all.bat -- --all --apply          remove ALL generated files
REM
REM Default base: %CLEANUP_BASE% if set, else /var/www (on Windows override
REM with --base or set CLEANUP_BASE).  When the configured base holds no www_*
REM dirs the run names /var/www/html and /data/www if either one does.
setlocal
set "SCRIPT_DIR=%~dp0"

REM Pick a working launcher: "py" existing does not guarantee "py -3" has a
REM registered runtime; probe it before committing, and fall back to python
REM (2026-12-19 audit: the old dispatch surfaced py's failure instead of
REM trying python).
set "PYCMD="
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "pass" >nul 2>&1
    if not errorlevel 1 set "PYCMD=py -3"
)
if not defined PYCMD set "PYCMD=python"
%PYCMD% "%SCRIPT_DIR%cleanup_all.py" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo cleanup_all finished with errors ^(exit %RC%^)
)
endlocal & exit /b %RC%
