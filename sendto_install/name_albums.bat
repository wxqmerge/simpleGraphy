@echo off
REM No EnableDelayedExpansion here: the parse loop accumulates dragged paths
REM into PSARGS, and delayed expansion eats every ! inside them, silently
REM corrupting filenames like trip!2026.zip. The %PSARGS% form is what the
REM sibling wrappers use, and the goto-based loop re-parses each turn, so it
REM always sees the current value.
setlocal
set "BIN_DIR=%USERPROFILE%\bin"
set "SCRIPT_DIR=%~dp0"
REM Find the .ps1: prefer %USERPROFILE%\bin, fall back to next to this .bat
set "PS1=%BIN_DIR%\name_albums.ps1"
if not exist "%PS1%" set "PS1=%SCRIPT_DIR%name_albums.ps1"

REM ============================================================
REM  name_albums.bat
REM
REM  Renames album zips to YYMMDD-Hike_Name.zip, working the date
REM  and the name out of messy download names.
REM
REM  HOW TO RUN
REM    Double-click this file               Process the current folder
REM    name_albums.bat "C:\ramblers"      Process every zip in that folder
REM    name_albums.bat "a.zip" "b.zip"    Process just those zips
REM    Drag one or more ZIPs onto this file Process them
REM    Drag a FOLDER onto this file         Process the zips inside it
REM    name_albums.bat -h                 Show this help
REM
REM  OPTIONS
REM    <zip or folder>...   What to process (repeatable)
REM    -y, --yes            Rename without asking
REM    -n, --dry-run        Show the plan only, change nothing
REM    -noexif              Do not open zips to read EXIF (faster)
REM    -h, -?, /?, --help   Show help
REM
REM  WHAT IT DOES
REM    - DATE comes from the name when present: 260413_ prefix, 5-25-26,
REM      01-05-2026, 5_25_2026, "July 13, 2026". Read month-first.
REM    - No date in the name -> capture date from EXIF of a few images
REM      inside the zip (needs exiftool; the most common date wins)
REM    - NAME is whatever words remain after the date and download
REM      junk (-1-001, -downloads, (1), -2) are dropped. Spelling and
REM      case are kept exactly as the file has them.
REM    - Looks like the same outing under two spellings? It is REPORTED,
REM      never merged. Nothing is ever deleted.
REM    - Name already taken -> -2, then -3, and so on
REM    - Asks before renaming; writes an undo CSV to %TEMP%
REM ============================================================

REM --- Parse arguments ---
set "PSARGS="
set "FLAGS="
:parse
if "%~1"=="" goto run
if /I "%~1"=="-h" goto help
if /I "%~1"=="-?" goto help
if /I "%~1"=="/?" goto help
if /I "%~1"=="--help" goto help
if /I "%~1"=="-y" ( set "FLAGS=%FLAGS% -Apply" & shift & goto parse )
if /I "%~1"=="--yes" ( set "FLAGS=%FLAGS% -Apply" & shift & goto parse )
if /I "%~1"=="-n" ( set "FLAGS=%FLAGS% -DryRun" & shift & goto parse )
if /I "%~1"=="--dry-run" ( set "FLAGS=%FLAGS% -DryRun" & shift & goto parse )
if /I "%~1"=="-noexif" ( set "FLAGS=%FLAGS% -NoExif" & shift & goto parse )
set "PSARGS=%PSARGS% "%~1""
shift
goto parse

REM --- Show help ---
:help
echo Usage: name_albums.bat [zip-or-folder]... [options]
echo.
echo   zip / folder       What to process; a folder means every zip in it
echo   -y, --yes          Rename without asking
echo   -n, --dry-run      Show the plan only, change nothing
echo   -noexif            Do not open zips to read EXIF
echo   -h, -?, /?, --help Show this help
echo.
echo Renames album zips to YYMMDD-Hike_Name.zip. Dates come from the
echo name when present, otherwise from EXIF inside the zip. Names keep
echo their own spelling; likely duplicates are reported, not merged.
goto end

REM --- Run ---
:run
if not defined PSARGS set "PSARGS="%CD%""
powershell -ExecutionPolicy Bypass -File "%PS1%" -Paths %PSARGS%%FLAGS%

:end
endlocal
pause
