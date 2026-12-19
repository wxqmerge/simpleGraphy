# Builds install.exe from install.cs (next to this script) using Windows
# PowerShell 5.1's built-in .NET Framework compiler, so the result runs on any
# Windows without the .NET SDK. Nothing machine-specific is baked into the
# exe any more (2026-12-15: the old build embedded this folder's absolute
# path as a fallback source; install.cs no longer has that fallback).
param([string]$OutFile)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $OutFile) { $OutFile = Join-Path $root 'install.exe' }

$cs = Get-Content -Raw -LiteralPath (Join-Path $root 'install.cs')

# Random per-run temp names (2026-12-19 audit): the old fixed names were a
# write-then-execute hand-off through predictable paths.
$suffix = [IO.Path]::GetRandomFileName()
$tmpCs = Join-Path $env:TEMP ("simpleGraphy_install_src_" + $suffix + ".cs")
Set-Content -LiteralPath $tmpCs -Value $cs -Encoding UTF8

$runner = @'
$ErrorActionPreference = 'Stop'
$src = Get-Content -Raw -LiteralPath '__CS__'
if (Test-Path -LiteralPath '__EXE__') { Remove-Item -LiteralPath '__EXE__' -Force }
Add-Type -TypeDefinition $src -OutputType ConsoleApplication -OutputAssembly '__EXE__' -ReferencedAssemblies 'System.dll','System.IO.Compression.dll','System.IO.Compression.FileSystem.dll'
if (-not (Test-Path -LiteralPath '__EXE__')) { throw 'compiler produced no output' }
'@
# double single quotes so apostrophes in paths survive the quoted literals below
$runner = $runner.Replace('__CS__', $tmpCs.Replace("'", "''"))
$runner = $runner.Replace('__EXE__', $OutFile.Replace("'", "''"))

$runnerTmp = Join-Path $env:TEMP ("simpleGraphy_install_build_" + $suffix + ".ps1")
Set-Content -LiteralPath $runnerTmp -Value $runner -Encoding UTF8

$ps51 = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
if (-not (Test-Path $ps51)) { $ps51 = 'powershell' }

& $ps51 -NoProfile -ExecutionPolicy Bypass -File $runnerTmp
$buildExit = $LASTEXITCODE
Remove-Item -LiteralPath $tmpCs, $runnerTmp -Force -ErrorAction SilentlyContinue
if ($buildExit -ne 0) { throw "install.exe build failed (exit $buildExit)" }

Write-Host "Built: $OutFile"
