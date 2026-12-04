param(
    [ValidateSet("onefile", "onedir", "both")]
    [string]$Mode = "onefile",
    [string]$Name = "PL_Diffusion_Analyzer_Portable",
    [string]$EntryPoint = "tools\app_entry.py",
    [string]$OutputDir = "dist",
    [string]$PythonExe = "",
    [switch]$SkipTests,
    [switch]$SkipPackageSmoke,
    [switch]$NoClean,
    [switch]$DisableUpdateCheck
)

$ErrorActionPreference = "Stop"

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

$AssetsDir = "src\pl_diffusion_analyzer\assets"
$IconPath = Join-Path $AssetsDir "asc_pl_processor.ico"
$AssetTarget = "pl_diffusion_analyzer\assets"

$HiddenImports = @(
    "matplotlib.backends.backend_qtagg",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtXml",
    "PySide6.QtSvg",
    "qframelesswindow",
    "sdtfile",
    "originpro",
    "pl_diffusion_analyzer._build_flags",
    "pl_diffusion_analyzer.batch",
    "pl_diffusion_analyzer.data_source",
    "pl_diffusion_analyzer.gui",
    "pl_diffusion_analyzer.line_profile",
    "pl_diffusion_analyzer.msd",
    "pl_diffusion_analyzer.msd_pages",
    "pl_diffusion_analyzer.msd_worker",
    "pl_diffusion_analyzer.preview_page",
    "pl_diffusion_analyzer.profiles",
    "pl_diffusion_analyzer.reader",
    "pl_diffusion_analyzer.sdt_export",
    "pl_diffusion_analyzer.spotlight_tour",
    "pl_diffusion_analyzer.theme",
    "pl_diffusion_analyzer.updater"
)

$CollectDataPackages = @(
    "matplotlib",
    "qfluentwidgets"
)

$ExcludedModules = @(
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtNetworkAuth",
    "PySide6.QtNfc",
    "PySide6.QtOpenGL",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQml",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialBus",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebSockets"
)

$RuntimeDllNames = @(
    "ffi.dll",
    "libffi-8.dll",
    "libcrypto-3-x64.dll",
    "libssl-3-x64.dll",
    "liblzma.dll",
    "LIBBZ2.dll"
)

function Invoke-Step([string]$StepName, [scriptblock]$Body) {
    Write-Host ""
    Write-Host "==> $StepName" -ForegroundColor Cyan
    & $Body
}

function Get-PythonRuntimeRoots {
    $code = "import sys, json; print(json.dumps([sys.prefix, sys.base_prefix]))"
    if (-not [string]::IsNullOrWhiteSpace($PythonExe)) {
        $json = & $PythonExe -c $code
    } else {
        $json = uv run --extra gui python -c $code
    }
    $roots = $json | ConvertFrom-Json
    foreach ($root in $roots) {
        if (-not [string]::IsNullOrWhiteSpace($root)) {
            $root
        }
    }
}

function Get-PythonRuntimeDlls {
    $dlls = @{}
    foreach ($root in Get-PythonRuntimeRoots) {
        foreach ($dir in @(
            (Join-Path $root "DLLs"),
            (Join-Path $root "Library\bin"),
            $root
        )) {
            if (-not (Test-Path -LiteralPath $dir)) { continue }
            foreach ($dllName in $RuntimeDllNames) {
                $candidate = Join-Path $dir $dllName
                if ((Test-Path -LiteralPath $candidate) -and (-not $dlls.ContainsKey($dllName))) {
                    $dlls[$dllName] = Get-Item -LiteralPath $candidate
                }
            }
        }
    }
    return $dlls.Values
}

function New-PyInstallerArgs([string]$BuildName, [switch]$OneFile) {
    $args = @(
        "--noconfirm",
        "--windowed",
        "--name", $BuildName,
        "--distpath", $OutputDir,
        "--workpath", "build",
        "--paths", "src"
    )
    if (-not $NoClean) { $args += "--clean" }
    if ($OneFile) { $args += "--onefile" }
    if (Test-Path -LiteralPath $IconPath) { $args += @("--icon", $IconPath) }
    if (Test-Path -LiteralPath $AssetsDir) { $args += @("--add-data", "$AssetsDir;$AssetTarget") }
    foreach ($dll in Get-PythonRuntimeDlls) {
        $args += @("--add-binary", "$($dll.FullName);.")
    }
    foreach ($package in $CollectDataPackages) {
        $args += @("--collect-data", $package)
    }
    foreach ($import in $HiddenImports) {
        $args += @("--hidden-import", $import)
    }
    foreach ($module in $ExcludedModules) {
        $args += @("--exclude-module", $module)
    }
    $args += $EntryPoint
    return $args
}

function Test-PackagedExe([string]$ExePath) {
    if (-not (Test-Path -LiteralPath $ExePath)) {
        throw "Packaged executable not found: $ExePath"
    }
    $env:PL_DIFFUSION_PACKAGE_SMOKE = "1"
    $env:QT_QPA_PLATFORM = "offscreen"
    try {
        & $ExePath
        if ($LASTEXITCODE -ne 0) {
            throw "Packaged smoke test failed with exit code $LASTEXITCODE"
        }
    }
    finally {
        Remove-Item Env:PL_DIFFUSION_PACKAGE_SMOKE -ErrorAction SilentlyContinue
        Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    }
}

$BuildFlagsPath = Join-Path $RepoRoot "src\pl_diffusion_analyzer\_build_flags.py"
$OriginalBuildFlags = $null
if ($DisableUpdateCheck -and (Test-Path -LiteralPath $BuildFlagsPath)) {
    $OriginalBuildFlags = Get-Content -LiteralPath $BuildFlagsPath -Raw
    Set-Content -LiteralPath $BuildFlagsPath -Value "`"`"`"Build-time feature flags for PL Diffusion Analyzer.`"`"`"`r`n`r`nENABLE_UPDATE_CHECK = False`r`n" -Encoding UTF8
}

try {
if (-not $SkipTests) {
    Invoke-Step "Running pytest test suite" {
        $env:QT_QPA_PLATFORM = "offscreen"
        $env:PYTHONPATH = Join-Path $RepoRoot "src"
        try {
            if (-not [string]::IsNullOrWhiteSpace($PythonExe)) {
                & $PythonExe -m pytest -q
            } else {
                uv run --extra gui --group dev pytest -q
            }
            if ($LASTEXITCODE -ne 0) { throw "pytest failed" }
        }
        finally {
            Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
            Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
        }
    }
}

if ($Mode -in @("onefile", "both")) {
    Invoke-Step "Building onefile portable executable ($Name.exe)" {
        $pyArgs = New-PyInstallerArgs -BuildName $Name -OneFile
        if (-not [string]::IsNullOrWhiteSpace($PythonExe)) {
            & $PythonExe -m PyInstaller @pyArgs
        } else {
            uv run --extra gui --with pyinstaller pyinstaller @pyArgs
        }
        if ($LASTEXITCODE -ne 0) {
            $exeCandidate = Join-Path $OutputDir "$Name.exe"
            if (-not (Test-Path -LiteralPath $exeCandidate)) {
                throw "PyInstaller onefile build failed with exit code $LASTEXITCODE"
            }
            Write-Warning "PyInstaller exited with $LASTEXITCODE (possibly antivirus PE lock); verifying generated exe..."
        }
    }
    if (-not $SkipPackageSmoke) {
        $exePath = Join-Path $OutputDir "$Name.exe"
        Invoke-Step "Running packaged smoke test on $exePath" {
            Test-PackagedExe -ExePath $exePath
        }
    }
}

if ($Mode -in @("onedir", "both")) {
    $DirName = "${Name}_Dir"
    Invoke-Step "Building onedir portable bundle ($DirName)" {
        $pyArgs = New-PyInstallerArgs -BuildName $DirName
        uv run --extra gui --with pyinstaller pyinstaller @pyArgs
        if ($LASTEXITCODE -ne 0) { throw "PyInstaller onedir build failed" }
    }
    if (-not $SkipPackageSmoke) {
        $exePath = Join-Path (Join-Path $OutputDir $DirName) "$DirName.exe"
        Invoke-Step "Running packaged smoke test on $exePath" {
            Test-PackagedExe -ExePath $exePath
        }
    }
}

Write-Host ""
Write-Host "Build completed successfully." -ForegroundColor Green
}
finally {
    if ($null -ne $OriginalBuildFlags) {
        Set-Content -LiteralPath $BuildFlagsPath -Value $OriginalBuildFlags -NoNewline -Encoding UTF8
    }
}
