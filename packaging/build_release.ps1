param(
    [string]$Version = "0.1.0",
    [string]$Repo = "Qiiamx/ArknightsStrongholdProtocolAssistant",
    [string]$PythonExe = "",
    [switch]$SkipWincap,
    [switch]$SkipPyInstaller,
    [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$BuildVenv = if ($PythonExe) { $PythonExe } else { Join-Path $Root ".build-venv\Scripts\python.exe" }
$BuildDir = Join-Path $Root "build"
$DistRoot = if ($OutDir) { $OutDir } else { Join-Path $Root "dist" }
$AppDir = Join-Path $DistRoot "ASPA"
$WincapExe = Join-Path $BuildDir "wincap\wincap.exe"

if (-not (Test-Path $BuildVenv)) {
    $cmd = Get-Command $BuildVenv -ErrorAction SilentlyContinue
    if ($cmd) { $BuildVenv = $cmd.Source }
}
if (-not (Test-Path $BuildVenv)) {
    throw "Python not found: $BuildVenv. Create .build-venv or pass -PythonExe."
}

# 1. Self-contained, compressed wincap (no .NET runtime required on the user's PC).
if (-not $SkipWincap) {
    Write-Host "[1/6] Publishing wincap.exe (self-contained)..." -ForegroundColor Cyan
    dotnet publish (Join-Path $Root "capture\src\WinCap.Cli\WinCap.Cli.csproj") `
        -c Release -r win-x64 --self-contained true `
        -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true `
        -p:EnableCompressionInSingleFile=true `
        -o (Join-Path $BuildDir "wincap") | Out-Null
}
if (-not (Test-Path $WincapExe)) { throw "wincap.exe not found: $WincapExe" }

# 2. Version injected into the frozen app.
Write-Host "[2/6] Writing version $Version..." -ForegroundColor Cyan
$versionModule = Join-Path $Root "spa_quicklook\_build_version.py"
"__version__ = `"$Version`"" | Set-Content -Path $versionModule -Encoding utf8

# 3. PyInstaller one-dir.
if (-not $SkipPyInstaller) {
    Write-Host "[3/6] Building ASPA.exe..." -ForegroundColor Cyan
    $env:WINCAP_EXE = $WincapExe
    Push-Location $Root
    try {
        & $BuildVenv -m PyInstaller --noconfirm --clean (Join-Path $Root "packaging\ASPA.spec") | Out-Null
    } finally {
        Pop-Location
    }
}
if (-not (Test-Path (Join-Path $AppDir "ASPA.exe"))) {
    throw "PyInstaller output missing: $AppDir\ASPA.exe"
}

# 4. 核心程序 -> app.zip（PyInstaller 已经把 spa_quicklook 排除在 exe 之外）
Write-Host "[4/6] Packing app.zip (core program)..." -ForegroundColor Cyan
$appZip = Join-Path $AppDir "app.zip"
& $BuildVenv (Join-Path $Root "packaging\make_app_zip.py") $appZip | Write-Host

# 5. 运行时文件：数据、版本、更新配置
Write-Host "[5/6] Assembling runtime..." -ForegroundColor Cyan
Copy-Item $WincapExe (Join-Path $AppDir "wincap.exe") -Force
$dataSrc = Join-Path $Root "spa_quicklook\data"
$dataDst = Join-Path $AppDir "data"
if (Test-Path $dataDst) { Remove-Item $dataDst -Recurse -Force }
Copy-Item $dataSrc $dataDst -Recurse -Force

$update = @{
    repo = $Repo
    asset = "ASPA-win-x64.zip"
    proxy = ""
} | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $AppDir "update.json"), $update, (New-Object System.Text.UTF8Encoding($false)))

$versionInfo = @{ version = $Version; repo = $Repo } | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $AppDir "app.version.json"), $versionInfo, (New-Object System.Text.UTF8Encoding($false)))
[IO.File]::WriteAllText((Join-Path $AppDir "version.json"), $versionInfo, (New-Object System.Text.UTF8Encoding($false)))

# 依赖指纹：requirements-build.txt 一变，客户端就知道这次必须走完整包。
# 必须先把换行统一成 LF 再哈希：CI (core.autocrlf) 和本地工作区的行尾不同，
# 直接哈希会让同一个 requirements 算出两个指纹，增量更新会被误判为依赖变化。
# 指纹覆盖所有「层 1」的输入：依赖清单、spec、启动器。任何一个变了，
# 客户端都必须走完整包；只改 app.zip 里的代码不会动到这里。
$runtimeInputs = @(
    "packaging\requirements-build.txt",
    "packaging\ASPA.spec",
    "bootstrap.py"
) | ForEach-Object {
    (([IO.File]::ReadAllText((Join-Path $Root $_))) -replace "`r`n", "`n")
}
$runtimeText = $runtimeInputs -join "`n"
$reqHash = [Security.Cryptography.SHA256]::Create().ComputeHash(
    [Text.Encoding]::UTF8.GetBytes($runtimeText)
)
$runtimeVersion = (($reqHash | ForEach-Object { $_.ToString("x2") }) -join "").Substring(0, 12)
[IO.File]::WriteAllText((Join-Path $AppDir "runtime.version"), $runtimeVersion, (New-Object System.Text.UTF8Encoding($false)))

foreach ($doc in @("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "CHANGELOG.md")) {
    $src = Join-Path $Root $doc
    if (Test-Path $src) { Copy-Item $src (Join-Path $AppDir $doc) -Force }
}

# 6. 全量包 + 增量包 + manifest
Write-Host "[6/6] Packaging zip + incremental..." -ForegroundColor Cyan
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = Join-Path $DistRoot "ASPA-win-x64.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
[System.IO.Compression.ZipFile]::CreateFromDirectory($AppDir, $zip)
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
"$hash  ASPA-win-x64.zip" | Set-Content -Path "$zip.sha256" -Encoding ascii

# 增量包就是 app.zip 本身（客户端只换这一个文件）
$incZip = Join-Path $DistRoot "app.zip"
Copy-Item $appZip $incZip -Force
$appHash = (Get-FileHash $incZip -Algorithm SHA256).Hash.ToLower()

$manifest = @{
    appVersion = $Version
    runtimeVersion = $runtimeVersion
    appAsset = "app.zip"
    appSha256 = $appHash
    fullAsset = "ASPA-win-x64.zip"
} | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $DistRoot "manifest.json"), $manifest, (New-Object System.Text.UTF8Encoding($false)))

$sizeMb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
$incKb = [math]::Round((Get-Item $incZip).Length / 1KB, 0)
Write-Host "Done: $zip ($sizeMb MB)" -ForegroundColor Green
Write-Host "Incremental: $incZip ($incKb KB)" -ForegroundColor Green
Write-Host "SHA256: $hash"
