# Build the Kairokee app for Windows and its installer:  dist\Kairokee-win (the app folder) and
# dist\Kairokee-Setup-<version>.exe. Runs on Windows 10/11 or GitHub Actions (.github/workflows/windows-app.yml).
#
#   powershell -ExecutionPolicy Bypass -File tools\build_windows_app.ps1 [-NoInstaller]
#
# Inside: Python, every package except PyTorch, ffmpeg, Deno, uv and the voice model (Demucs). PyTorch differs
# per PC (NVIDIA or processor; the NVIDIA one is 2.6 GB, over GitHub's 2 GB limit per file), so the app
# downloads the right one on first start (app/desktop_app.py), like setup\launch.ps1 does.
# Versions and checksums are read from setup\launch.ps1, so both stay the same.
# The installer needs Inno Setup 6 (ISCC.exe); -NoInstaller only prepares the folder.
param([switch]$NoInstaller)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $PSScriptRoot
$Dist = Join-Path $Root 'dist'
$Work = Join-Path $Dist 'work-win'
$R = Join-Path $Dist 'Kairokee-win'
$RceditUrl = 'https://github.com/electron/rcedit/releases/download/v2.0.0/rcedit-x64.exe'
$RceditSha = '3e7801db1a5edbec91b49a24a094aad776cb4515488ea5a4ca2289c400eade2a'

function Step($t) { Write-Host ''; Write-Host "== $t" -ForegroundColor Cyan }
function Fetch([string]$Url, [string]$Dest, [string]$Sha) {
    & curl.exe -fsSL --retry 5 --retry-delay 3 -o $Dest $Url
    if ($LASTEXITCODE -ne 0) { throw "download failed: $Url" }
    $got = (Get-FileHash -Algorithm SHA256 $Dest).Hash.ToLowerInvariant()
    if ($got -ne $Sha.ToLowerInvariant()) { throw "checksum mismatch: $Url" }
}
function Exec([string]$Exe, [string[]]$ArgList) {
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed (code $LASTEXITCODE): $($ArgList -join ' ')" }
}

# the versions, addresses and checksums setup\launch.ps1 uses (read without running it)
$launch = Join-Path $Root 'setup\launch.ps1'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($launch, [ref]$null, [ref]$null)
$wanted = 'TorchVersion|TorchAudioVersion|TorchVisionVersion|CudaBuilds|CpuIndex|MinCompute|BlackwellCompute|OrtDirectML|UvUrl|UvSha|FfmpegUrls|FfmpegSha|DenoUrl|DenoSha|PyTag'
foreach ($st in $ast.EndBlock.Statements) {
    if ($st.Extent.Text -match "^\`$($wanted)\s*=") { . ([scriptblock]::Create($st.Extent.Text)) }
}
$Version = ((Select-String -Path (Join-Path $Root 'app\kairokee.py') -Pattern '^APP_VERSION = "(.+)"').Matches[0].Groups[1].Value)
Write-Host "Kairokee $Version for Windows (PyTorch $TorchVersion is downloaded on first start)"

Step 'Clean'
if (Test-Path $Dist) { Remove-Item -Recurse -Force $Dist }
foreach ($d in @($Work, "$R\bin", "$R\app", "$R\setup", "$R\tools", "$R\models\torch\hub\checkpoints")) { New-Item -ItemType Directory -Force $d | Out-Null }
$env:UV_CACHE_DIR = Join-Path $Work 'uv-cache'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_HTTP_TIMEOUT = '300'

Step 'uv (installer tool: used for building, and by the app to unpack PyTorch)'
Fetch $UvUrl "$Work\uv.zip" $UvSha
Expand-Archive -Force "$Work\uv.zip" "$Work\uv"
$Uv = (Get-ChildItem "$Work\uv" -Recurse -Filter uv.exe | Select-Object -First 1).FullName
Copy-Item $Uv "$R\bin\uv.exe"

Step 'Python 3.11 (a standalone copy)'
Exec $Uv @('python', 'install', '3.11', '--install-dir', "$Work\python", '--no-bin')
$pySrc = Get-ChildItem "$Work\python" -Directory -Filter 'cpython-3.11*' | Select-Object -First 1
Copy-Item -Recurse $pySrc.FullName "$R\python"
Get-ChildItem "$R\python\Lib" -Filter EXTERNALLY-MANAGED -ErrorAction SilentlyContinue | Remove-Item -Force
$Py = "$R\python\python.exe"
Exec $Py @('-c', 'import sys; print(sys.version)')

Step 'Packages (PyTorch only to bring in what it needs; PyTorch itself is removed again)'
Exec $Uv @('pip', 'install', '--python', $Py, '--break-system-packages', "torch==$TorchVersion", "torchaudio==$TorchAudioVersion", "torchvision==$TorchVisionVersion", '--index-url', $CpuIndex)
Exec $Uv @('pip', 'install', '--python', $Py, '--break-system-packages', '-r', "$Root\setup\requirements.txt", '-c', "$Root\setup\constraints.txt", 'pip', 'pywebview')
& $Uv pip freeze --python $Py | Out-File -Encoding ascii "$R\versions.txt"
Select-String -Path "$R\versions.txt" -Pattern '^(torch|pywebview|pythonnet|yt-dlp|onnxruntime)==' | ForEach-Object { $_.Line }
Exec $Uv @('pip', 'uninstall', '--python', $Py, '--break-system-packages', 'torch', 'torchaudio', 'torchvision')

Step 'Trim parts the app never uses'
foreach ($d in @('Lib\test', 'Lib\idlelib', 'Lib\tkinter', 'Lib\turtledemo', 'Lib\ensurepip', 'Lib\lib2to3\tests', 'tcl', 'Scripts')) {
    if (Test-Path "$R\python\$d") { Remove-Item -Recurse -Force "$R\python\$d" }
}
Get-ChildItem "$R\python" -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

Step 'App files'
Copy-Item "$Root\app\*.py" "$R\app\"
Copy-Item -Recurse "$Root\app\static" "$R\app\static"
foreach ($f in @('selftest.py', 'prefetch.py', 'dml_bench.py', 'mirror.txt', 'constraints.txt')) { Copy-Item "$Root\setup\$f" "$R\setup\" }
Copy-Item "$Root\tools\smoke_test.py" "$R\tools\"     # for the automatic test of the finished app
Copy-Item "$Root\README.md" "$R\"
# what the app installs on first start (the same as setup\launch.ps1)
[ordered]@{
    TorchVersion = $TorchVersion; TorchAudioVersion = $TorchAudioVersion; TorchVisionVersion = $TorchVisionVersion
    CpuIndex = $CpuIndex; CudaBuilds = $CudaBuilds; MinCompute = $MinCompute; BlackwellCompute = $BlackwellCompute
    OrtDirectML = $OrtDirectML; PyTag = $PyTag
} | ConvertTo-Json -Depth 4 | Out-File -Encoding ascii "$R\setup\app_versions.json"
Get-Content "$R\setup\app_versions.json"

Step 'Precompile'
& $Py -m compileall -q -j 0 "$R\python\Lib" "$R\app" "$R\setup" "$R\tools" | Out-Null

Step 'ffmpeg, ffprobe, Deno'
Fetch $FfmpegUrls[0] "$Work\ffmpeg.zip" $FfmpegSha
Expand-Archive -Force "$Work\ffmpeg.zip" "$Work\ffmpeg"
foreach ($b in @('ffmpeg.exe', 'ffprobe.exe')) { Copy-Item (Get-ChildItem "$Work\ffmpeg" -Recurse -Filter $b | Select-Object -First 1).FullName "$R\bin\" }
Fetch $DenoUrl "$Work\deno.zip" $DenoSha
Expand-Archive -Force "$Work\deno.zip" "$R\bin"
Exec "$R\bin\ffmpeg.exe" @('-hide_banner', '-version') | Select-Object -First 1

Step 'The voice model (Demucs)'
$d = (& $Py -c "import sys; sys.path.insert(0, r'$Root\setup'); import prefetch as p; n, s, u = p.DEMUCS; print(n, s, u[0])").Split(' ')
Fetch $d[2] "$R\models\torch\hub\checkpoints\$($d[0])" $d[1]

Step 'Microsoft C++ runtime next to Python (PyTorch needs it; saves users installing it)'
foreach ($dll in @('msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll', 'msvcp140_atomic_wait.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'concrt140.dll', 'vcomp140.dll')) {
    $src = Join-Path $env:SystemRoot "System32\$dll"
    if ((Test-Path $src) -and (-not (Test-Path "$R\python\$dll"))) { Copy-Item $src "$R\python\"; Write-Host "  $dll" }
}

Step 'Kairokee.exe (pythonw.exe with the Kairokee name and icon, so Windows shows Kairokee, not Python)'
Fetch $RceditUrl "$Work\rcedit.exe" $RceditSha
Copy-Item "$R\python\pythonw.exe" "$R\python\Kairokee.exe"
Exec "$Work\rcedit.exe" @("$R\python\Kairokee.exe", '--set-icon', "$Root\app\static\icon.ico",
    '--set-version-string', 'FileDescription', 'Kairokee', '--set-version-string', 'ProductName', 'Kairokee',
    '--set-version-string', 'OriginalFilename', 'Kairokee.exe', '--set-version-string', 'InternalName', 'Kairokee',
    '--set-file-version', "$Version.0.0", '--set-product-version', $Version)
$probe = "$Work\probe.txt"
$p = Start-Process -FilePath "$R\python\Kairokee.exe" -ArgumentList @('-c', "`"import sys, webview; open(r'$probe', 'w').write(sys.executable)`"") -Wait -PassThru
if (($p.ExitCode -ne 0) -or (-not (Test-Path $probe))) { throw "Kairokee.exe does not run Python (code $($p.ExitCode))" }
Write-Host "  runs: $(Get-Content $probe)"

$size = [math]::Round(((Get-ChildItem $R -Recurse -File | Measure-Object -Sum Length).Sum) / 1MB)
Write-Host "  app folder: $size MB"

if (-not $NoInstaller) {
    Step 'Installer (Inno Setup)'
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) { throw 'Inno Setup 6 is not installed (https://jrsoftware.org/isdl.php), or use -NoInstaller.' }
    Exec $iscc @('/Q', "/DStage=$R", "/DVersion=$Version", "/DOut=$Dist", "$Root\windows\Kairokee.iss")
    $exe = Join-Path $Dist "Kairokee-Setup-$Version.exe"
    Write-Host "  $exe  ($([math]::Round((Get-Item $exe).Length / 1MB)) MB to download)"
}
Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
Write-Host ''
Write-Host 'Done.' -ForegroundColor Green
