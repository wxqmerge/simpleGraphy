# Rename undated photos by their EXIF capture date, in place.
# Version: 1.1

#
# Usage:
#   rename_dates.ps1                 -> process the current directory (recursively)
#   rename_dates.ps1 -Target <dir>   -> process that directory (recursively)
#   rename_dates.ps1 -Target <file>  -> rename just that one file
#
# Behavior:
#   - Recurses into subfolders (e.g. pan* folders) to find photos.
#   - A name that already starts with a date (YYYY.MM.DD... or PXL_YYYYMMDD...)
#     is left as-is.
#   - A name with NO date (e.g. raw ARW/CR2/NEF like DSC02799.ARW) is renamed,
#     IN PLACE, to  YYYY.MM.DDHH.MM.SS<original-name>.<ext>  using the EXIF
#     capture date (DateTimeOriginal) read via exiftool.
#   - Files are NOT moved; each stays in the folder it is found in.
#   - No date in name AND no EXIF date -> left alone.
#
# Sidecars (.caption / .xmp) named after the file are renamed to match.
#
# Requires exiftool for the no-date case. Looked up in this order:
#   1. next to this script (exiftool.exe in the same folder)  <- portable
#   2. %USERPROFILE%\bin\exiftool.exe
#   3. anywhere on PATH
# If not found, no-date files are simply skipped.

param([string]$Target = "")

$extPattern = '\.(jpg|jpeg|heic|cr2|arw|nef|raw|dng|srw|orf|pef|sr2|sr3|raf)$'
$renamed = 0
$skipped = 0
$failed = 0

# Resolve exiftool once: next to this script, then %USERPROFILE%\bin, then PATH.
$script:exiftool = $null
$candidates = @(
    (Join-Path $PSScriptRoot "exiftool.exe"),
    (Join-Path $env:USERPROFILE "bin\exiftool.exe")
)
foreach ($c in $candidates) {
    if (Test-Path -LiteralPath $c) { $script:exiftool = $c; break }
}
if (-not $script:exiftool) {
    $cmd = Get-Command exiftool -ErrorAction SilentlyContinue
    if ($cmd) { $script:exiftool = $cmd.Source }
}

# Verify exiftool actually runs
if ($script:exiftool) {
    $ver = (& $script:exiftool -ver 2>$null) -join ' '
    Write-Host "rename_dates v1.1 | exiftool $ver ($($script:exiftool))"
} else {
    Write-Host "rename_dates v1.1 | WARNING: exiftool not found - undated files will be skipped"
}

# Return the EXIF capture date as "YYYY.MM.DDHH.MM.SS", or $null if absent.
function Get-ExifStamp {
    param([string]$Path)
    if (-not $script:exiftool) { return $null }
    $tags = @('DateTimeOriginal', 'CreateDate', 'DateTime')
    $pattern = '(\d{4}):(\d{2}):(\d{2})\s+(\d{2}):(\d{2}):(\d{2})'
    foreach ($tag in $tags) {
        $out = (& $script:exiftool "-$tag" $Path 2>$null) -join ' '
        $m = [regex]::Match($out, $pattern)
        if ($m.Success) {
            $stamp = "$($m.Groups[1].Value).$($m.Groups[2].Value).$($m.Groups[3].Value)$($m.Groups[4].Value).$($m.Groups[5].Value).$($m.Groups[6].Value)"
            if ($stamp -match '^\d{4}\.\d{2}\.\d{4}\.\d{2}\.\d{2}$') {
                return $stamp
            }
        }
    }
    return $null
}

# Rename one undated file in place using its EXIF capture date. Names that
# already carry a date are left alone. $f is a FileInfo.
function Process-File {
    param($f)
    $base = $f.BaseName
    $newName = $f.Name

    # Already has a date in the name -> leave as-is.
    if ($base -match '^\d{4}\.\d{2}\.\d{2}' -or $base -match '^PXL_\d{8}') {
        return
    }

    # Undated -> rename in place using the EXIF capture date.
    $stamp = Get-ExifStamp $f.FullName
    if (-not $stamp) {
        Write-Host "SKIP (no date): $($f.Name)"
        $script:skipped++
        return
    }

    $newName = $stamp + $base + $f.Extension
    $target = Join-Path $f.DirectoryName $newName
    if (Test-Path -LiteralPath $target) {
        Write-Host "SKIP (exists): $newName"
        $script:skipped++
        return
    }

    try {
        Rename-Item -LiteralPath $f.FullName -NewName $newName -ErrorAction Stop
        Write-Host "Renamed: $($f.Name) -> $newName  (in $($f.DirectoryName))"
        $script:renamed++
    } catch {
        # A failed rename must not be counted as a success (2026-12-15 audit)
        Write-Host "FAIL rename: $($f.Name) - $($_.Exception.Message)"
        $script:failed++
        return
    }

    foreach ($sidecar in @('caption', 'xmp')) {
        $sidecarPath = Join-Path $f.DirectoryName "$($f.Name).$sidecar"
        if (Test-Path -LiteralPath $sidecarPath) {
            try {
                Rename-Item -LiteralPath $sidecarPath -NewName "$newName.$sidecar" -ErrorAction Stop
            } catch {
                Write-Host "WARN sidecar not renamed: $sidecarPath - $($_.Exception.Message)"
                $script:failed++
            }
        }
    }
}

# Rename undated photos in a directory tree (recursively), in place.
function Process-Directory {
    param([string]$Dir)
    # .thumbs/.lr exclusion (2026-12-19 audit): generated trees keep their
    # derived assets in dot-dirs that carry the Hidden attribute on Windows
    # (skipped without -Force) but NOT on Linux-origin trees - where the walk
    # would see them and spawn exiftool for thousands of files that can never
    # be renamed (they carry no EXIF). No -Force added: hidden FILES
    # elsewhere should stay out of the walk, as before.
    $files = Get-ChildItem -LiteralPath $Dir -Recurse -ErrorAction SilentlyContinue | Where-Object {
        -not $_.PSIsContainer -and $_.Name -match $extPattern -and
        $_.FullName -notmatch '\\\.(thumbs|lr)\\'
    }
    foreach ($f in $files) {
        Process-File $f
    }
}

# --- main ---
if ($Target -and (Test-Path -LiteralPath $Target -PathType Leaf)) {
    $leaf = Get-Item -LiteralPath $Target
    if ($leaf.Name -notmatch $extPattern) {
        Write-Host "SKIP (not a photo): $($leaf.Name)"
        $skipped++
    } else {
        Write-Host "Renaming single file: $Target"
        Process-File $leaf
    }
} else {
    $dir = if ($Target) { $Target } else { (Get-Location).Path }
    Write-Host "Renaming undated photos in: $dir (recursively)"
    Process-Directory $dir
}

Write-Host "Done. Renamed: $renamed | Skipped: $skipped | Failed: $failed"
# A failed rename is not a successful run (2026-12-15 audit)
if ($failed -gt 0) { exit 1 }
