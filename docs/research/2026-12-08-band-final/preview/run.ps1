# Build, render and capture the band before and after this change. Run from the repo root in
# PowerShell. Needs Node 24 (its built-in type stripper) and playwright-cli; downloads nothing.
#   powershell -NoProfile -ExecutionPolicy Bypass -File docs/research/2026-12-08-band-final/preview/run.ps1
$ErrorActionPreference = 'Stop'
$proof = 'docs/research/2026-12-08-band-final'
$scratch = 'work/band-final'
$browser = (Resolve-Path 'docs/research/2026-12-07-band-v3/preview/playwright.json').Path
$capture = (Resolve-Path "$proof/preview/capture.js").Path
New-Item -ItemType Directory -Force "$scratch/src-before", "$proof/screenshots" | Out-Null
# "Before" is the band at the branch point with main (0.2.66).
$base = git merge-base HEAD main
foreach ($file in 'data.ts', 'register.tsx', 'views.tsx') {
    # cmd's redirection keeps the bytes; PowerShell 5.1 would re-encode the UTF-8 text.
    cmd /c "git show ${base}:hooks/csa-status/$file > $scratch\src-before\$file"
}
foreach ($variant in 'before', 'after') {
    $source = if ($variant -eq 'before') { "$scratch/src-before" } else { 'hooks/csa-status' }
    $out = "$scratch/$variant"
    New-Item -ItemType Directory -Force "$out/shots" | Out-Null
    node "$proof/preview/build.mjs" $source "$out/js"
    node "$proof/preview/render.mjs" "$out/js" "$out/html"
    # playwright-cli blocks file: URLs, so serve the pages on loopback.
    Push-Location $out
    $server = Start-Process python.exe -ArgumentList '-m', 'http.server', '18766', '--bind', '127.0.0.1', '--directory', 'html' -WindowStyle Hidden -PassThru
    try {
        foreach ($try in 1..20) { try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18766/loaded-700.html | Out-Null; break } catch { Start-Sleep -Milliseconds 250 } }
        playwright-cli.cmd -s=csa-band-final open http://127.0.0.1:18766/loaded-700.html --config="$browser" | Out-Null
        playwright-cli.cmd -s=csa-band-final --raw run-code --filename="$capture" | Set-Content -Encoding utf8 layout.json
    } finally {
        playwright-cli.cmd -s=csa-band-final close | Out-Null
        Stop-Process -Id $server.Id
        Pop-Location
    }
    if ((Get-Content -Raw "$out/layout.json") -match '### Error') { throw "The $variant capture failed: $(Get-Content -Raw "$out/layout.json")" }
    Get-ChildItem "$out/shots/*.png" | ForEach-Object { Copy-Item $_.FullName "$proof/screenshots/$variant-$($_.Name)" -Force }
    Copy-Item "$out/layout.json" "$proof/layout-$variant.json" -Force
}
