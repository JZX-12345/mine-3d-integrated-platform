#requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($projectRoot)) {
    $projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
}
Set-Location -LiteralPath $projectRoot

$python = Join-Path $projectRoot '.mine-env\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Write-Host '未找到项目虚拟环境：.mine-env\Scripts\python.exe' -ForegroundColor Red
    Write-Host '请按 README.md 的“从头安装”创建环境并安装后端依赖。'
    exit 1
}

$distIndex = Join-Path $projectRoot 'web\dist\index.html'
if (-not (Test-Path -LiteralPath $distIndex -PathType Leaf)) {
    Write-Host '未找到前端构建产物：web\dist\index.html' -ForegroundColor Red
    Write-Host '请先在 web 目录执行 npm install 和 npm run build，然后重新运行本脚本。'
    exit 1
}

$qgisCandidate = 'D:/Qgis/bin/python-qgis-ltr.bat'
if ([string]::IsNullOrWhiteSpace($env:MINE_QGIS_PYTHON) -and (Test-Path -LiteralPath $qgisCandidate -PathType Leaf)) {
    $env:MINE_QGIS_PYTHON = $qgisCandidate
    Write-Host "已检测到 QGIS，设置 MINE_QGIS_PYTHON=$qgisCandidate"
}

$injectedDeepSeekKey = $false
if ([string]::IsNullOrWhiteSpace($env:DEEPSEEK_API_KEY)) {
    $secretFile = Join-Path $projectRoot '.secrets\deepseek.dpapi'
    if (Test-Path -LiteralPath $secretFile -PathType Leaf) {
        $secureKey = $null
        $cipherText = $null
        $plainKey = $null
        $bstr = [IntPtr]::Zero
        try {
            $cipherText = (Get-Content -LiteralPath $secretFile -Raw -ErrorAction Stop).Trim()
            if ([string]::IsNullOrWhiteSpace($cipherText)) {
                throw '密钥文件为空'
            }
            $secureKey = ConvertTo-SecureString -String $cipherText -ErrorAction Stop
            $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
            $plainKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
            if ([string]::IsNullOrWhiteSpace($plainKey)) {
                throw '密钥为空'
            }
            $env:DEEPSEEK_API_KEY = $plainKey
            $injectedDeepSeekKey = $true
        } catch {
            Write-Host 'DeepSeek：加密密钥文件无法读取或解密，将使用本地规则。' -ForegroundColor Yellow
            if ($injectedDeepSeekKey) {
                Remove-Item Env:DEEPSEEK_API_KEY -ErrorAction SilentlyContinue
                $injectedDeepSeekKey = $false
            }
        } finally {
            if ($bstr -ne [IntPtr]::Zero) {
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
            $plainKey = $null
            $cipherText = $null
            Remove-Variable plainKey, secureKey, cipherText -ErrorAction SilentlyContinue
        }
    }
}

if ($injectedDeepSeekKey) {
    Write-Host 'DeepSeek：已从本用户加密文件加载密钥，服务结束后自动清除该环境变量。'
} elseif ([string]::IsNullOrWhiteSpace($env:DEEPSEEK_API_KEY)) {
    Write-Host 'DeepSeek：未配置密钥，使用本地规则。'
} else {
    Write-Host 'DeepSeek：使用当前环境变量中的密钥（不写入文件）。'
}

Write-Host '模拟矿井平台：http://127.0.0.1:8765'
Write-Host '按 Ctrl+C 停止服务。'
$exitCode = 1
try {
    & $python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
    $exitCode = $LASTEXITCODE
} finally {
    if ($injectedDeepSeekKey) {
        Remove-Item Env:DEEPSEEK_API_KEY -ErrorAction SilentlyContinue
        $injectedDeepSeekKey = $false
    }
}
exit $exitCode
