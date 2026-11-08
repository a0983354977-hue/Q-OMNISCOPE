$ErrorActionPreference = "Stop"
$studioDirectory = Join-Path $PSScriptRoot "qomniscope-studio"
$cargoDirectory = Join-Path $env:USERPROFILE ".cargo\bin"

if (Test-Path -LiteralPath $cargoDirectory -PathType Container) {
    $env:PATH = "$cargoDirectory;$env:PATH"
}

Push-Location $studioDirectory
try {
    npm run build
    if ($LASTEXITCODE -ne 0) {
        throw "Studio 前端建置失敗，結束代碼：$LASTEXITCODE。"
    }

    npm run tauri -- build --no-bundle
    if ($LASTEXITCODE -ne 0) {
        throw "Tauri 桌面程式建置失敗，結束代碼：$LASTEXITCODE。"
    }
} finally {
    Pop-Location
}

Write-Host "Studio 執行檔位置："
Write-Host (Join-Path $studioDirectory "src-tauri\target\release\qomniscope-studio.exe")
