# Rename album zips to YYMMDD-Hike_Name.zip, working out the date and the name
# from messy download names.
# Version: 1.0
#
# Usage:
#   name_albums.ps1 -Paths "C:\ramblers"              -> every *.zip in that folder
#   name_albums.ps1 -Paths "a.zip" "b.zip"            -> just those zips
#   name_albums.ps1 -Paths ... -DryRun                -> show the plan, change nothing
#   name_albums.ps1 -Paths ... -Apply                 -> rename without asking
#   name_albums.ps1 -Paths ... -NoExif                -> never open a zip for EXIF
#
# What it works out:
#   DATE   from the name, in any of: YYMMDD prefix (260413_...), M-D-YY, M-D-YYYY,
#          M_D_YYYY, "July 13, 2026", "13 July 2026". Dates are read as
#          month-day-year; a name that only works as day-month-year is swapped
#          and reported. No date in the name -> the earliest capture date from
#          EXIF of a few images inside the zip (exiftool), using the most common
#          date among the samples so one stray old photo cannot win.
#   NAME   whatever words are left after the date and the download suffix
#          (-1-001, -downloads, (1), -2) are removed. Spelling and capitalisation
#          are kept exactly as the file has them; nothing is merged or renamed
#          into someone else's wording.
#   REPORT names that look like the same outing (Levenshtein similarity on the
#          letters only, ignoring hike/amble/trail/loop/and/to/the/lope/walk),
#          so spelling variants such as Camp Jolly and Camp Jolley are flagged.
#          Nothing is deleted or merged.
#
# On a name collision the newer plan gets -2, then -3, and so on.
# Renames are listed before anything happens, and each run writes an
# old-to-new CSV in %TEMP% so it can be undone.
#
# Needs exiftool only for zips whose names carry no date. Looked up in this order:
#   1. next to this script (exiftool.exe in the same folder)  <- portable
#   2. %USERPROFILE%\bin\exiftool.exe
#   3. anywhere on PATH

param(
    [string[]]$Paths = @(),
    [switch]$DryRun,
    [switch]$Apply,
    [switch]$NoExif,
    [int]$Samples = 8
)

$imgPattern = '\.(jpg|jpeg|heic|heif|png|webp|tif|tiff|cr2|arw|nef|dng)$'
$stopWords = @('hike', 'hikes', 'walking', 'walk', 'amble', 'meander', 'meandering',
               'trail', 'trails', 'loop', 'loops', 'lope', 'to', 'and', 'the', 'a',
               'of', 'out', 'andback', 'round', 'trip', 'day')
$months = @{
    'january' = 1; 'february' = 2; 'march' = 3; 'april' = 4; 'may' = 5; 'june' = 6;
    'july' = 7; 'august' = 8; 'september' = 9; 'october' = 10; 'november' = 11; 'december' = 12
}

Write-Host "name_albums v1.0"

# ---------------------------------------------------------------- exiftool ----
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
if ($script:exiftool) {
    $ver = (& $script:exiftool -ver 2>$null) -join ' '
    Write-Host "  exiftool $ver ($($script:exiftool))"
} elseif (-not $NoExif) {
    Write-Host "  WARNING: exiftool not found - zips with no date in the name will be left alone"
}

# ------------------------------------------------------------- small utils ----
# Two strings reduced to letters only, for comparing spellings.
function Get-NameKey {
    param([string]$Name)
    $clean = ($Name.ToLowerInvariant() -replace '[^a-z]', '')
    foreach ($w in $stopWords) {
        if ($clean.Length -gt $w.Length) { $clean = $clean.Replace($w, '') }
    }
    return $clean
}

# Levenshtein distance, iterative, two rows.
function Get-Distance {
    param([string]$a, [string]$b)
    if ($a -eq $b) { return 0 }
    if ($a.Length -eq 0) { return $b.Length }
    if ($b.Length -eq 0) { return $a.Length }
    $prev = @()
    for ($j = 0; $j -le $b.Length; $j++) { $prev += $j }
    for ($i = 1; $i -le $a.Length; $i++) {
        $cur = @($i)
        for ($j = 1; $j -le $b.Length; $j++) {
            $cost = 1
            if ($a[$i - 1] -eq $b[$j - 1]) { $cost = 0 }
            $cur += [Math]::Min([Math]::Min($cur[$j - 1] + 1, $prev[$j] + 1), $prev[$j - 1] + $cost)
        }
        $prev = $cur
    }
    return $prev[$b.Length]
}

# Similarity of two album names as a 0..1 value.
function Get-Similarity {
    param([string]$a, [string]$b)
    $ka = Get-NameKey $a
    $kb = Get-NameKey $b
    if ($ka.Length -eq 0 -or $kb.Length -eq 0) { return 0 }
    if ($ka -eq $kb) { return 1 }
    $d = Get-Distance $ka $kb
    $longer = [Math]::Max($ka.Length, $kb.Length)
    return 1 - ($d / $longer)
}

# Build "YYMMDD" from parts, or $null when the parts are not a real date.
function Format-Day {
    param($y, $m, $d)
    $yy = [int]$y
    if ($yy -lt 100) { $yy = 2000 + $yy }
    $mm = [int]$m
    $dd = [int]$d
    if ($mm -lt 1 -or $mm -gt 12) { return $null }
    if ($dd -lt 1 -or $dd -gt 31) { return $null }
    return ("{0:D2}{1:D2}{2:D2}" -f ($yy % 100), $mm, $dd)
}

# Find a date in an album name. Returns a hashtable with Day, Text and Note.
function Find-DateInName {
    param([string]$Base)

    # 260413_Camp_Jolly
    $m = [regex]::Match($Base, '(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)')
    if ($m.Success) {
        $day = Format-Day $m.Groups[1].Value $m.Groups[2].Value $m.Groups[3].Value
        if ($day) { return @{ Day = $day; Text = $m.Value; Note = 'name YYMMDD' } }
    }

    # Month names: "July 13, 2026" or "13 July 2026"
    foreach ($mm in [regex]::Matches($Base, '(?i)(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{2,4})')) {
        $num = $months[$mm.Groups[1].Value.ToLowerInvariant()]
        if (-not $num) { $num = Find-MonthNum $mm.Groups[1].Value }
        $day = Format-Day $mm.Groups[3].Value $num $mm.Groups[2].Value
        if ($day) { return @{ Day = $day; Text = $mm.Value; Note = 'name month-name' } }
    }
    foreach ($mm in [regex]::Matches($Base, '(?i)(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*,?\s*(\d{2,4})')) {
        $num = $months[$mm.Groups[2].Value.ToLowerInvariant()]
        if (-not $num) { $num = Find-MonthNum $mm.Groups[2].Value }
        $day = Format-Day $mm.Groups[3].Value $num $mm.Groups[1].Value
        if ($day) { return @{ Day = $day; Text = $mm.Value; Note = 'name month-name' } }
    }

    # 5-25-26, 01-05-26, 5_25_2026
    $m = [regex]::Match($Base, '(?<!\d)(\d{1,2})([-_])(\d{1,2})\2(\d{2}|\d{4})(?!\d)')
    if ($m.Success) {
        $a = [int]$m.Groups[1].Value
        $b = [int]$m.Groups[3].Value
        $day = Format-Day $m.Groups[4].Value $a $b
        $note = 'name M-D-Y'
        if (-not $day) {
            # only works read day-first, so swap it
            $day = Format-Day $m.Groups[4].Value $b $a
            $note = 'name D-M-Y (swapped)'
        }
        if ($day) { return @{ Day = $day; Text = $m.Value; Note = $note } }
    }

    return $null
}

# Long month names that the abbreviation table above might have missed.
function Find-MonthNum {
    param([string]$Text)
    $t = $Text.ToLowerInvariant()
    foreach ($k in $months.Keys) {
        if ($k.StartsWith($t.TrimEnd('.'))) { return $months[$k] }
    }
    return $null
}

# Strip the date and the download suffixes, keep the album's own wording.
function Get-AlbumName {
    param([string]$Base, [string]$DateText)
    $name = $Base
    if ($DateText) { $name = $name.Replace($DateText, ' ') }
    # browser and Drive download suffixes: -1-001, (1), [1], -downloads, -2
    $name = $name -replace '(?i)-downloads$', ' '
    $name = $name -replace '-\d+-\d{3}$', ' '
    $name = $name -replace '\(\d+\)$', ' '
    $name = $name -replace '\[\d+\]$', ' '
    $name = $name -replace '-\d+$', ' '
    $name = $name.TrimEnd('.', ',')
    # collapse spaces, dots and hyphens into single underscores
    $name = $name -replace '[-_.\s]+', '_'
    $name = $name.Trim('_')
    return $name
}

# Earliest/most common capture date from a few images inside a zip.
function Find-DateInZip {
    param([string]$ZipPath)
    if (-not $script:exiftool) { return $null }
    if (-not (Test-Path -LiteralPath "$env:TEMP")) { return $null }

    $work = Join-Path $env:TEMP ("name_albums_" + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $found = @()
    try {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($ZipPath)
        try {
            $imgs = @($zip.Entries | Where-Object { $_.Name -match $imgPattern -and $_.Length -gt 0 } |
                      Sort-Object FullName | Select-Object -First $Samples)
            foreach ($e in $imgs) {
                $safe = ($e.FullName -replace '[^\w.\-]', '_')
                $dest = Join-Path $work $safe
                $dir = Split-Path $dest -Parent
                if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
                $in = $e.Open()
                $out = [IO.File]::Create($dest)
                $in.CopyTo($out)
                $out.Dispose()
                $in.Dispose()
            }
        } finally {
            $zip.Dispose()
        }

        $samplePaths = @(Get-ChildItem -LiteralPath $work -Recurse -File | ForEach-Object { $_.FullName })
        if ($samplePaths.Count -eq 0) { return $null }

        $raw = & $script:exiftool -q -S -f -d '%Y:%m:%d' -DateTimeOriginal -CreateDate -DateCreated -GPSDateStamp `
                 @samplePaths 2>$null
        foreach ($line in $raw) {
            $mm = [regex]::Match($line, '(\d{4}):(\d{2}):(\d{2})')
            if (-not $mm.Success) { continue }
            $day = Format-Day $mm.Groups[1].Value.Substring(2) $mm.Groups[2].Value $mm.Groups[3].Value
            if ($day) { $found += $day }
        }
    } catch {
        Write-Host "     (could not read $([IO.Path]::GetFileName($ZipPath)): $($_.Exception.Message))"
        return $null
    } finally {
        if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
    }

    if ($found.Count -eq 0) { return $null }
    # most common date; ties go to the earlier one
    $ranked = $found | Group-Object | Sort-Object @{Expression = { $_.Count }; Descending = $true },
                                                    @{Expression = { $_.Name }; Ascending = $true }
    return $ranked[0].Name
}

# ------------------------------------------------------------- gather input ----
if ($Paths.Count -eq 0) { $Paths = @((Get-Location).Path) }

$zips = @()
foreach ($p in $Paths) {
    if (Test-Path -LiteralPath $p -PathType Container) {
        $inFolder = @(Get-ChildItem -LiteralPath $p -Filter *.zip -File)
        if ($inFolder.Count -eq 0) { Write-Host "no *.zip in $p" }
        $zips += $inFolder
    } elseif (Test-Path -LiteralPath $p -PathType Leaf) {
        if ($p -match '\.zip$') { $zips += Get-Item -LiteralPath $p }
        else { Write-Host "SKIP (not a zip): $p" }
    } else {
        Write-Host "SKIP (not found): $p"
    }
}
if ($zips.Count -eq 0) { Write-Host 'Nothing to do.'; exit 0 }

Write-Host ("planning {0} zip(s)" -f $zips.Count)
Write-Host ''

# ------------------------------------------------------------------- plan ----
$plan = @()
$notes = @()
$byName = @{}

foreach ($z in $zips) {
    $base = [IO.Path]::GetFileNameWithoutExtension($z.Name)
    $hit = Find-DateInName $base
    $day = $null
    $source = ''
    $dateText = $null
    if ($hit) {
        $day = $hit.Day
        $dateText = $hit.Text
        $source = $hit.Note
        if ($hit.Note -like '*swapped*') { $notes += "$($z.Name): date only makes sense day-first, read as $day" }
    }

    $name = Get-AlbumName $base $dateText
    if (-not $name) {
        $name = 'Album'
        $notes += "$($z.Name): no words left after removing the date - used 'Album'"
    }

    if (-not $day -and -not $NoExif) {
        Write-Host "  reading EXIF from $((Split-Path $z.Name -Leaf)) ..."
        $day = Find-DateInZip $z.FullName
        if ($day) { $source = 'exif inside zip' }
    }

    $item = [ordered]@{
        File   = $z
        Old    = $z.Name
        Day    = $day
        Name   = $name
        Source = $source
        New    = $null
    }

    if (-not $day) {
        $item.New = $null
        if ($NoExif) { $notes += "$($z.Name): no date in the name and EXIF was skipped (-NoExif)" }
        else { $notes += "$($z.Name): no date found in the name or inside the zip" }
    } else {
        $item.New = "$day-$name.zip"
    }

    $plan += [pscustomobject]$item
    $key = Get-NameKey $name
    if ($key) {
        if (-not $byName.ContainsKey($key)) { $byName[$key] = @() }
        $byName[$key] += $name
    }
}

# Two passes so a run is safe to repeat: first reserve the names of files that
# are ALREADY in the target format (YYMMDD-Name or YYMMDD-Name-2), then give the
# rest a free name, adding -2, -3 ... only when something else wants the same one.
$taken = @{}
$final = @()
$already = 0
foreach ($p in $plan) {
    if (-not $p.Day) { $final += $p; continue }
    $stem = "$($p.Day)-$($p.Name)"
    if ($p.Old -eq "$stem.zip" -or $p.Old -match ('^' + [regex]::Escape($stem) + '-\d+\.zip$')) {
        Write-Host ("  {0,-52}  already named correctly" -f $p.Old)
        $p.New = $p.Old
        $taken[$p.Old.ToLowerInvariant()] = $true
        $already++
        continue
    }
    $final += $p
}

foreach ($p in @($final | Where-Object { $_.Day } | Sort-Object Day, Name)) {
    $ideal = "$($p.Day)-$($p.Name).zip"
    $candidate = $ideal
    $n = 2
    while ($taken.ContainsKey($candidate.ToLowerInvariant()) -or
           ((Test-Path -LiteralPath (Join-Path $p.File.DirectoryName $candidate)) -and
            ($candidate -ine $p.Old))) {
        $candidate = "$($p.Day)-$($p.Name)-$n.zip"
        $n++
    }
    if ($candidate -ne $ideal) { $notes += "$($p.Old): '$ideal' is already taken, using '$candidate'" }
    $p.New = $candidate
    $taken[$candidate.ToLowerInvariant()] = $true
}

Write-Host ''
Write-Host ("{0,-52} {1,-46} {2}" -f 'CURRENT', 'NEW', 'DATE FROM')
Write-Host ('-' * 122)
foreach ($p in $final) {
    if ($p.New) {
        Write-Host ("{0,-52} {1,-46} {2}" -f $p.Old, $p.New, $p.Source)
    } else {
        Write-Host ("{0,-52} {1,-46} {2}" -f $p.Old, 'LEFT ALONE - no date', '-')
    }
}

# ------------------------------------------------------- duplicate report ----
$flags = @()
$keys = @($byName.Keys)
for ($i = 0; $i -lt $keys.Count; $i++) {
    for ($j = $i + 1; $j -lt $keys.Count; $j++) {
        $sim = Get-Similarity $byName[$keys[$i]][0] $byName[$keys[$j]][0]
        if ($sim -ge 0.82) { $flags += ("{0} ~= {1}  ({2:P0} similar)" -f $byName[$keys[$i]][0], $byName[$keys[$j]][0], $sim) }
    }
}

if ($notes.Count -gt 0) {
    Write-Host ''
    Write-Host 'notes:'
    foreach ($n in $notes) { Write-Host "  - $n" }
}
if ($flags.Count -gt 0) {
    Write-Host ''
    Write-Host 'possible same outing (spelling/naming variants - nothing is merged):'
    foreach ($f in $flags) { Write-Host "  ? $f" }
}

$todo = @($final | Where-Object { $_.New })
Write-Host ''
Write-Host ("renames: {0}   left alone: {1}   already correct: {2}   flagged: {3}" -f `
    $todo.Count, ($final.Count - $todo.Count), $already, $flags.Count)
if ($todo.Count -eq 0) { Write-Host 'Nothing to rename.'; exit 0 }

# ------------------------------------------------------------------- apply ----
$go = $Apply
if (-not $Apply -and -not $DryRun) {
    $answer = Read-Host 'Rename these now? [y/N]'
    if ($answer -and $answer.ToLowerInvariant() -eq 'y') { $go = $true }
}
if (-not $go) {
    Write-Host 'Dry run - nothing renamed.'
    exit 0
}

$mapPath = Join-Path $env:TEMP ("name_albums_" + (Get-Date -Format 'yyyyMMdd-HHmmss') + ".csv")
# dir column: with multiple -Paths folders the undo map could not say WHICH
# folder each zip came from (2026-12-19 audit)
$rows = foreach ($p in $todo) { [pscustomobject]@{ old = $p.Old; new = $p.New; dir = $p.File.DirectoryName } }
$rows | Export-Csv -LiteralPath $mapPath -NoTypeInformation

$done = 0
foreach ($p in $todo) {
    try {
        Rename-Item -LiteralPath $p.File.FullName -NewName $p.New
        Write-Host "  RENAMED $($p.Old) -> $($p.New)"
        $done++
    } catch {
        Write-Host "  FAILED  $($p.Old) : $($_.Exception.Message)"
    }
}
Write-Host ''
Write-Host "Done. Renamed: $done of $($todo.Count)"
Write-Host "Undo map: $mapPath"
