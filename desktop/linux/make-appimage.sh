#!/usr/bin/env bash
# Pack the PyInstaller folder into one AppImage.
#   bash desktop/linux/make-appimage.sh dist/Wirefly Wirefly-x86_64.AppImage
# Downloads pinned appimagetool and runtime releases (checksums below) into ~/.cache/wirefly-appimage.
set -euo pipefail

APPIMAGETOOL_URL=https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage
APPIMAGETOOL_SHA256=ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
RUNTIME_URL=https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d

src=$(readlink -f "$1")
out=$2
here=$(dirname "$(readlink -f "$0")")
root=$(dirname "$(dirname "$here")")
cache=${XDG_CACHE_HOME:-$HOME/.cache}/wirefly-appimage
mkdir -p "$cache"

fetch() { # url sha256 file
  if [ ! -f "$3" ] || ! echo "$2  $3" | sha256sum -c --status; then
    curl -fsSL -o "$3.part" "$1"
    echo "$2  $3.part" | sha256sum -c --status || { echo "checksum mismatch: $1" >&2; exit 1; }
    mv "$3.part" "$3"
  fi
}
fetch "$APPIMAGETOOL_URL" "$APPIMAGETOOL_SHA256" "$cache/appimagetool"
fetch "$RUNTIME_URL" "$RUNTIME_SHA256" "$cache/runtime"
chmod +x "$cache/appimagetool"

appdir=$(mktemp -d)/Wirefly.AppDir
mkdir -p "$appdir/usr/lib"
cp -a "$src" "$appdir/usr/lib/wirefly"
install -m 755 "$here/AppRun" "$appdir/AppRun"
cp "$here/dev.wirefly.Wirefly.desktop" "$appdir/"
cp "$root/backend/src/wirefly/assets/icon.png" "$appdir/dev.wirefly.Wirefly.png"
ln -s dev.wirefly.Wirefly.png "$appdir/.DirIcon"

# no FUSE in containers and on some CI runners: run appimagetool extracted
ARCH=x86_64 "$cache/appimagetool" --appimage-extract-and-run --no-appstream \
  --runtime-file "$cache/runtime" "$appdir" "$out" >/dev/null
rm -rf "$(dirname "$appdir")"
ls -la "$out"
