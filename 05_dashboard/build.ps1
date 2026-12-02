# Wrapper PowerShell tiện ích gọi build.py (hỗ trợ chuột phải "Run with PowerShell" trên Windows)
param([switch]$NoOpen)
$pyArgs = @(Join-Path $PSScriptRoot "build.py")
if ($NoOpen) { $pyArgs += "--no-open" }
& python @pyArgs
