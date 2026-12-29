$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

$versions = @{
    'openssl-3.5.10.tar.gz' = 'https://github.com/openssl/openssl/releases/download/openssl-3.5.10'
    'ngtcp2-1.27.1.tar.gz' = 'https://github.com/ngtcp2/ngtcp2/releases/download/v1.27.1'
}
$hashes = Get-Content "$PSScriptRoot\..\link\quic\SHA256SUMS"
$build = (New-Item -ItemType Directory "$PSScriptRoot\..\build\win64").FullName
$prefix = "$build\pin"
foreach ($name in $versions.Keys) {
    $item = "$build\$name"
    Invoke-WebRequest "$($versions[$name])/$name" -OutFile $item
    $digest = (Get-FileHash $item -Algorithm SHA256).Hash
    if ($hashes -notcontains "$digest  $name") { throw "SHA-256 mismatch: $name" }
    Write-Host "Verified $digest  $name"
    tar -xf $item -C $build
}

Push-Location "$build\openssl-3.5.10"
try {
    perl Configure VC-WIN64A shared no-asm no-tests no-docs "--prefix=$prefix" --libdir=lib
    try {
        nmake /S install_sw *> "$build\openssl.log"
    } catch {
        Get-Content "$build\openssl.log" -Tail 30
        throw
    }
} finally {
    Pop-Location
}
$env:PATH = "$prefix\bin;$env:PATH"
& "$prefix\bin\openssl.exe" version
$groups = & "$prefix\bin\openssl.exe" list -tls-groups -tls1_3
if (($groups -join ' ') -cnotmatch '\bX25519MLKEM768\b') { throw 'Required TLS group missing' }
Write-Host "TLS 1.3 groups: $groups"

cmake -S "$build\ngtcp2-1.27.1" -B "$build\ng" -A x64 `
    -DENABLE_LIB_ONLY=ON -DENABLE_STATIC_LIB=OFF -DENABLE_OPENSSL=ON -DBUILD_TESTING=OFF `
    "-DOPENSSL_ROOT_DIR=$prefix" "-DOPENSSL_INCLUDE_DIR=$prefix\include" `
    "-DOPENSSL_SSL_LIBRARY=$prefix\lib\libssl.lib" "-DOPENSSL_CRYPTO_LIBRARY=$prefix\lib\libcrypto.lib"
cmake --build "$build\ng" --config Release --parallel 2
cmake --install "$build\ng" --config Release --prefix "$prefix"
Copy-Item "$build\openssl-3.5.10\LICENSE.txt" "$prefix\LICENSE-OpenSSL.txt"
Copy-Item "$build\ngtcp2-1.27.1\COPYING" "$prefix\LICENSE-ngtcp2.txt"
