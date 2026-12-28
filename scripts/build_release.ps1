<#
.SYNOPSIS
    将 VideoMerger 打包为单文件 Windows 可执行程序（PyInstaller onefile）。

.DESCRIPTION
    版本号从 merger/constants.py 的 APP_VERSION 读取，不在这里另写一份。
    打包产物落在 dist/：VideoMerger.exe 与按版本号命名的副本 VideoMerger-<version>.exe。
    可选依赖 tkinterdnd2 若已安装则一并隐藏导入，缺失时不影响打包。

.PARAMETER Python
    用来打包的 Python 解释器全路径；默认使用项目约定的 Python 3.12。

.PARAMETER KeepSpec
    保留 PyInstaller 生成的 .spec 文件（默认不保留，.gitignore 已排除）。

.EXAMPLE
    pwsh scripts/build_release.ps1
    pwsh scripts/build_release.ps1 -Python "C:\Python312\python.exe"
#>

[CmdletBinding()]
param(
    [string]$Python = "C:\Users\黄东\AppData\Local\Programs\Python\Python312\python.exe",
    [switch]$KeepSpec
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

if (-not (Test-Path $Python)) {
    throw "找不到 Python 解释器：$Python"
}

# 版本号集中在 constants.py，避免脚本与代码各写一份。
$Version = (& $Python -c "from merger.constants import APP_VERSION; print(APP_VERSION)").Trim()
Write-Host "==> 打包 VideoMerger v$Version"

# 可选依赖：装了就隐藏导入并收集其 tcl/tk 数据文件，没装照常打包。
$HasDnd2 = (& $Python -c "import importlib.util; print(bool(importlib.util.find_spec('tkinterdnd2')))").Trim()
$Hidden = @()
if ($HasDnd2 -eq "True") {
    $Hidden += "--hidden-import", "tkinterdnd2"
    $Hidden += "--collect-data", "tkinterdnd2"
    Write-Host "==> 检测到可选依赖 tkinterdnd2，已加入隐藏导入与数据收集"
}

$Icon = Join-Path $Root "VideoMerger.ico"
$Args = @(
    "-m", "PyInstaller",
    "--noconfirm", "--clean",
    "--onefile", "--windowed",
    "--name", "VideoMerger"
)
if (Test-Path $Icon) {
    $Args += "--icon", $Icon
}
$Args += $Hidden
$Args += "video_merger.py"

& $Python @Args
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败（退出码 $LASTEXITCODE）"
}

$Exe = Join-Path $Root "dist\VideoMerger.exe"
if (-not (Test-Path $Exe)) {
    throw "打包未产出 $Exe"
}

$Versioned = Join-Path $Root ("dist\VideoMerger-{0}.exe" -f $Version)
Copy-Item $Exe $Versioned -Force
Write-Host ("==> 产物：{0}" -f $Versioned)

if (-not $KeepSpec) {
    Get-ChildItem -Path $Root -Filter "*.spec" -File | Remove-Item -Force
}

Write-Host "==> 打包完成"
