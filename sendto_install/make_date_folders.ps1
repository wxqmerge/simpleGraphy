# Move photos into per-date (YYMMDD) folders, at the top level of a folder.
# Version: 1.2

#
# Usage:
#   make_date_folders.ps1                 -> organize the current directory
#   make_date_folders.ps1 -Target <dir>   -> organize that directory
#   make_date_folders.ps1 -Target <file>  -> move just that one file
#
# Behavior (top level only; subfolders are NOT scanned):
#   - A name that already starts with a date (YYYY.MM.DD... or PXL_YYYYMMDD...)
#     is moved as-is into the matching YYMMDD folder.
#   - A name with NO date (e.g. raw ARW/CR2/NEF like DSC02799.ARW) is renamed
#     to  YYYY.MM.DDHH.MM.SS<original-name>.<ext>  using the EXIF capture date
#     (DateTimeOriginal) read via exiftool, then moved into the matching YYMMDD
#     folder.
#   - No date in name AND no EXIF date -> left alone.
#
# Sidecars (.caption / .xmp) named after the file are moved along and renamed
# to match when the photo is renamed.
#
# Requires exiftool for the no-date case. Looked up in this order:
#   1. next to this script (exiftool.exe in the same folder)  <- portable
#   2. %USERPROFILE%\bin\exiftool.exe
#   3. anywhere on PATH
# If not found, no-date files are simply skipped.

param([string]$Target = "")

$extensions = @('JPG','jpg','jpeg','JPEG','HEIC','heic','CR2','cr2','ARW','arw','NEF','nef','RAW','raw','DNG','dng','SRW','srw','ORF','orf','PEF','pef','SR2','sr2','SR3','sr3','RAF','raf')
$moved = 0
$skipped = 0
$renamed = 0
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
    Write-Host "make_date_folders v1.2 | exiftool $ver ($($script:exiftool))"
} else {
    Write-Host "make_date_folders v1.2 | WARNING: exiftool not found - undated files will be skipped"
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

# Move one photo into its YYMMDD folder (renaming undated files first). $f is a
# FileInfo.
function Process-File {
    param($f)
    $base = $f.BaseName
    $folderName = $null
    $newName = $f.Name

    if ($base -match '^\d{4}\.\d{2}\.\d{2}') {
        $dateRaw = $base.Substring(0, 10)
        $dateClean = $dateRaw -replace '\.', ''
        $folderName = $dateClean.Substring(2, 6)
    }
    elseif ($base -match '^PXL_\d{8}') {
        $folderName = $base.Substring(6, 6)
    }
    else {
        $stamp = Get-ExifStamp $f.FullName
        if ($stamp) {
            $newName = $stamp + $base + $f.Extension
            $datePart = $stamp.Substring(0, 10)
            $folderName = ($datePart -replace '\.', '').Substring(2, 6)
        }
    }

    if (-not $folderName) {
        Write-Host "SKIP (no date): $($f.Name)"
        $script:skipped++
        return
    }

    $folder = Join-Path $f.DirectoryName $folderName
    if (-not (Test-Path -LiteralPath $folder)) {
        # New-Item has no -LiteralPath in Windows PowerShell 5.1 (the shell the
        # .bat wrappers launch), so use -Path; folder names are digits only.
        New-Item -ItemType Directory -Path $folder | Out-Null
        Write-Host "Created: $folder"
    }
    if (-not (Test-Path -LiteralPath $folder)) {
        # v1.1 counted this as a move even though nothing moved - be honest.
        Write-Host "FAIL (cannot create folder $folder): $($f.Name)"
        $script:failed++
        return
    }

    $target = Join-Path $folder $newName
    if (Test-Path -LiteralPath $target) {
        Write-Host "SKIP (exists): $($f.Name)"
        $script:skipped++
        return
    }

    Move-Item -LiteralPath $f.FullName -Destination $target
    if (-not $?) {
        Write-Host "FAIL (move): $($f.Name)"
        $script:failed++
        return
    }
    if ($newName -ne $f.Name) {
        Write-Host "Renamed+Moved: $($f.Name) -> $folder/$newName"
        $script:renamed++
    } else {
        Write-Host "Moved: $($f.Name) -> $folder/"
    }
    $script:moved++

    foreach ($sidecar in @('caption', 'xmp')) {
        $sidecarPath = Join-Path $f.DirectoryName "$($f.Name).$sidecar"
        if (Test-Path -LiteralPath $sidecarPath) {
            $sidecarTarget = Join-Path $folder "$newName.$sidecar"
            if (Test-Path -LiteralPath $sidecarTarget) {
                Write-Host "SKIP (exists): $newName.$sidecar"
            } else {
                Move-Item -LiteralPath $sidecarPath -Destination $sidecarTarget
                if (-not $?) {
                    # The photo moved but its sidecar did not - say so (2026-12-15 audit)
                    Write-Host "FAIL (sidecar move): $sidecarPath"
                    $script:failed++
                }
            }
        }
    }
}

# Move photos at the top level of a directory into their YYMMDD folders.
function Process-Directory {
    param([string]$Dir)
    # Each file is enumerated once: Windows wildcards are case-insensitive, so
    # a .ARW file would otherwise be seen twice (once per 'ARW' and 'arw' entry).
    $seen = @{}
    foreach ($ext in $extensions) {
        # -LiteralPath keeps [ ] * ? in the folder name out of wildcard duty;
        # -Filter wildcards are the intended part and stay.
        $files = Get-ChildItem -LiteralPath $Dir -Filter "*.$ext" -ErrorAction SilentlyContinue | Where-Object { -not $_.PSIsContainer }
        foreach ($f in $files) {
            if ($seen.ContainsKey($f.FullName)) { continue }
            $seen[$f.FullName] = $true
            Process-File $f
        }
    }
}

# --- main ---
if ($Target -and (Test-Path -LiteralPath $Target -PathType Leaf)) {
    $leaf = Get-Item -LiteralPath $Target
    if ($extensions -notcontains $leaf.Extension.TrimStart('.')) {
        Write-Host "SKIP (not a photo): $($leaf.Name)"
        $skipped++
    } else {
        Write-Host "Organizing single file: $Target"
        Process-File $leaf
    }
} else {
    $dir = if ($Target) { $Target } else { (Get-Location).Path }
    Write-Host "Organizing photos in: $dir (top level only)"
    Process-Directory $dir
}

Write-Host "Done. Moved: $moved | Renamed: $renamed | Skipped: $skipped | Failed: $failed"
if ($failed -gt 0) { exit 1 }
