# Qt $VERSION for macOS by aqtinstall (3.3.0, from PyPI, in a throwaway virtual environment of
# wjtest's Python): it fetches Qt's open-source packages from Qt's servers and checks each
# against Qt's list of their checksums.
. ./mac-lib.sh
/opt/python/bin/python3 -m venv aqt
./aqt/bin/python -m pip install -q --disable-pip-version-check aqtinstall==3.3.0
mkdir -p "$PREFIX"
./aqt/bin/aqt install-qt mac desktop "$VERSION" clang_64 -O "$PREFIX"
[ -x "$PREFIX/$VERSION/macos/bin/qtpaths" ] || { echo "wjtest: toolset $ID: Qt isn't where it should be" >&2; exit 1; }
chown -R root:wheel "$PREFIX"
chmod -R a+rX "$PREFIX"
