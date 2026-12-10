# Rust: rustup's installer (pinned), which installs the toolchain $VERSION into $PREFIX with nothing
# changed for the user (RUSTUP_HOME, CARGO_HOME and PATH are the machine's, set by wjtest).
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'rustup-init.exe'
$env:RUSTUP_HOME = "$env:PREFIX\rustup"
$env:CARGO_HOME = "$env:PREFIX\cargo"
& .\rustup-init.exe -y --no-modify-path --profile minimal --default-toolchain $env:VERSION
if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: rustup-init failed ($LASTEXITCODE)" }
