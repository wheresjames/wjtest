# Rust: rustup's installer (pinned), which installs the toolchain $VERSION into $PREFIX.
. ./mac-lib.sh
fetch rustup-init
chmod +x rustup-init
RUSTUP_HOME="$PREFIX/rustup" CARGO_HOME="$PREFIX/cargo" ./rustup-init -y --no-modify-path --profile minimal --default-toolchain "$VERSION"
chown -R root:wheel "$PREFIX"
chmod -R a+rX "$PREFIX"
# Cargo keeps what it downloads (crates, git sources) in CARGO_HOME: every user's to write.
chmod -R a+rwX "$PREFIX/cargo"
