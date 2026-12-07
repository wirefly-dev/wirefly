#!/usr/bin/env bash
# Build the Linux desktop app as CI does (ubuntu-22.04: glibc 2.35), in a container, from any machine.
#
#   docker run --rm -v "$PWD":/src:ro -v /tmp/bn-linux:/out -e OWNER="$(id -u):$(id -g)" \
#     ubuntu:22.04 bash /src/desktop/linux/build-in-container.sh
#
# Works on a copy of the repository (the mounted one is read-only), leaves dist/Wirefly and
# Wirefly-x86_64.AppImage in /out, owned by OWNER.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

apt-get update -qq
# build tools, and the libraries the app links that a desktop has (PyInstaller collects what is not
# in desktop/linux/excludelist.txt, so they must be here to be found)
apt-get install -y -qq --no-install-recommends \
  ca-certificates curl git binutils xz-utils file \
  libgl1 libegl1 libopengl0 libxkbcommon0 libxkbcommon-x11-0 libfontconfig1 libfreetype6 libdbus-1-3 \
  libxcb1 libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 \
  libxcb-shape0 libxcb-xfixes0 libxcb-xinerama0 libxcb-xkb1 libxcomposite1 libxdamage1 libxrandr2 \
  libxtst6 libxshmfence1 libxkbfile1 libnss3 libasound2 libgbm1 libglib2.0-0 libwayland-client0 \
  libwayland-cursor0 libwayland-egl1 >/dev/null

curl -fsSL https://nodejs.org/dist/v22.12.0/node-v22.12.0-linux-x64.tar.xz | tar -xJ -C /opt
export PATH="/opt/node-v22.12.0-linux-x64/bin:$PATH"
curl -LsSf https://astral.sh/uv/0.13.8/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh >/dev/null

mkdir /work
tar -C /src --exclude=./node_modules --exclude='*/node_modules' --exclude=./dist --exclude=./build \
  --exclude='*/.venv' --exclude='*/dist' --exclude=./.git -cf - . | tar -C /work -xf -
cd /work

(cd frontend && npm ci --no-audit --no-fund --silent && npm run build --silent)
uv run --project backend --frozen --no-dev --extra desktop --with pyinstaller --with pillow --with uv \
  pyinstaller desktop/wirefly.spec --noconfirm --log-level WARN

uv run --project backend --frozen --no-dev python desktop/check_glibc.py dist/Wirefly 2.35
bash desktop/linux/make-appimage.sh dist/Wirefly Wirefly-x86_64.AppImage

rm -rf /out/Wirefly /out/Wirefly-x86_64.AppImage
cp -a dist/Wirefly Wirefly-x86_64.AppImage /out/
chown -R "${OWNER:-0:0}" /out/Wirefly /out/Wirefly-x86_64.AppImage
du -sh /out/Wirefly /out/Wirefly-x86_64.AppImage
