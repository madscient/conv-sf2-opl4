<#
.SYNOPSIS
  sf2opl4 を動かすのに要るものを、このフォルダの .runtime の中に入れる。

.DESCRIPTION
  uv、Python、numpy、PySide6、sounddevice を入れる。管理者の権限は要らない。
  PATH やレジストリ、すでに入っている Python は変えない。やり直すときは .runtime を消してもう一度実行する。
#>
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
# Windows PowerShell 5.1 の既定では GitHub と TLS で話せないことがある
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
[Console]::OutputEncoding = [Text.Encoding]::UTF8

# 版を上げるときは、setup.sh の値も揃える
$UvVersion = '0.14.0'
$UvSha256 = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'

$Runtime = Join-Path $PSScriptRoot '.runtime'
$UvDir = Join-Path $Runtime "uv-$UvVersion"
$Uv = Join-Path $UvDir 'uv.exe'
$Python = Join-Path $Runtime 'venv\Scripts\python.exe'

function Stop-Setup([string]$Message) {
    Write-Host ''
    Write-Host "失敗: $Message" -ForegroundColor Red
    exit 1
}

if (-not [Environment]::Is64BitOperatingSystem) { Stop-Setup '64bit の Windows が必要です。' }

if (-not (Test-Path $Uv)) {
    Write-Host '[1/3] uv を取得しています'
    New-Item -ItemType Directory -Force $UvDir | Out-Null
    $zip = Join-Path $UvDir 'uv.zip'
    try {
        Invoke-WebRequest -UseBasicParsing -OutFile $zip `
            "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
    } catch {
        Stop-Setup "uv を取得できませんでした。ネットワークの接続を確かめてください。`n$($_.Exception.Message)"
    }
    if ((Get-FileHash -Algorithm SHA256 $zip).Hash -ne $UvSha256) {
        Remove-Item $zip
        Stop-Setup '取得した uv の検査値が合いません。通信の途中で書き換えられた可能性があります。'
    }
    Expand-Archive -Force $zip $UvDir
    Remove-Item $zip
} else {
    Write-Host '[1/3] uv はあります'
}

$env:UV_CACHE_DIR = Join-Path $Runtime 'cache'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Runtime 'python'
$env:UV_PROJECT_ENVIRONMENT = Join-Path $Runtime 'venv'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_PYTHON_INSTALL_REGISTRY = '0'
$env:UV_PYTHON_INSTALL_BIN = '0'

Write-Host '[2/3] Python と部品を入れています（初回は数分かかります）'
& $Uv sync --project $PSScriptRoot --frozen --extra gui --python 3.13
if ($LASTEXITCODE -ne 0) { Stop-Setup 'Python か部品を入れられませんでした。上の表示を確かめてください。' }

Write-Host '[3/3] 動くかを確かめています'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONPATH = $PSScriptRoot
& $Python -c 'import numpy, sounddevice, sf2opl4; from PySide6.QtWidgets import QApplication; QApplication([])'
if ($LASTEXITCODE -ne 0) { Stop-Setup '入れたものが動きません。上の表示を確かめてください。' }

Write-Host ''
Write-Host '終わりました。sf2opl4.cmd をダブルクリックすると始まります。' -ForegroundColor Green
