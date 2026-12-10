# The POCO C++ Libraries $VERSION from their source release (pinned, checked), built with Apple's
# clang by wjtest's CMake and Ninja (installed before it in this build) into $PREFIX, as dylibs
# named by their full path there (a program finds them without an rpath of its own). Crypto,
# NetSSL and JWT need OpenSSL, which macOS has none to build with: they're left out.
. ./mac-lib.sh
fetch poco.tar.gz
mkdir src
tar -xzf poco.tar.gz --strip-components=1 -C src
rm poco.tar.gz
echo "wjtest: toolset $ID: building it" >&2
cmake=/opt/cmake/CMake.app/Contents/bin/cmake
"$cmake" -S src -B build -G Ninja -DCMAKE_MAKE_PROGRAM=/opt/ninja/ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$PREFIX" -DCMAKE_INSTALL_NAME_DIR="$PREFIX/lib" \
  -DENABLE_CRYPTO=OFF -DENABLE_NETSSL=OFF -DENABLE_JWT=OFF -DENABLE_DATA_MYSQL=OFF -DENABLE_DATA_POSTGRESQL=OFF \
  -DENABLE_DATA_ODBC=OFF -DENABLE_APACHECONNECTOR=OFF -DENABLE_TESTS=OFF -DENABLE_SAMPLES=OFF >build.log 2>&1 ||
  { tail -40 build.log >&2; exit 1; }
"$cmake" --build build >>build.log 2>&1 || { tail -40 build.log >&2; exit 1; }
"$cmake" --install build >>build.log 2>&1 || { tail -40 build.log >&2; exit 1; }
[ -f "$PREFIX/lib/libPocoFoundation.dylib" ] || { echo "wjtest: toolset $ID: its libraries aren't where they should be" >&2; exit 1; }
chown -R root:wheel "$PREFIX"
chmod -R a+rX "$PREFIX"
