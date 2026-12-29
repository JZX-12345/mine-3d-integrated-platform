#requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    Write-Host '本脚本仅支持 Windows：密钥使用当前 Windows 用户的 DPAPI 加密。' -ForegroundColor Red
    exit 1
}

Write-Host '为当前 Windows 用户保存 DeepSeek API 密钥；输入时不在屏幕上显示。'
$secureKey = Read-Host -AsSecureString '请输入 DeepSeek API Key'
if ($null -eq $secureKey -or $secureKey.Length -eq 0) {
    Write-Host '未输入密钥，已取消；现有密钥文件未被修改。' -ForegroundColor Yellow
    exit 1
}

$exitCode = 1
$protected = $null
try {
    $protected = ConvertFrom-SecureString -SecureString $secureKey
    if ([string]::IsNullOrWhiteSpace($protected)) {
        throw '无法生成加密内容'
    }

    $projectRoot = $PSScriptRoot
    if ([string]::IsNullOrWhiteSpace($projectRoot)) {
        $projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
    }
    $secretDir = Join-Path $projectRoot '.secrets'
    $secretFile = Join-Path $secretDir 'deepseek.dpapi'
    if (-not (Test-Path -LiteralPath $secretDir -PathType Container)) {
        New-Item -ItemType Directory -Path $secretDir -Force | Out-Null
    }
    Set-Content -LiteralPath $secretFile -Value $protected -Encoding ascii -NoNewline -Force
    Write-Host '密钥已用当前 Windows 用户的 DPAPI 加密保存到 .secrets\deepseek.dpapi。'
    Write-Host '若平台正在运行，请先按 Ctrl+C 停止，再重新运行 启动平台.ps1 使新密钥生效。'
    $exitCode = 0
} catch {
    Write-Host '保存密钥失败，未输出密钥内容；请重新运行本脚本。' -ForegroundColor Red
    $exitCode = 1
} finally {
    $protected = $null
    if ($null -ne $secureKey) {
        try { $secureKey.Dispose() } catch {}
    }
    Remove-Variable protected, secureKey -ErrorAction SilentlyContinue
}
exit $exitCode
