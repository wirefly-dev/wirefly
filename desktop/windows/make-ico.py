"""Windows icon for the installer and the exe, from the app's PNG.

    python desktop/windows/make-ico.py backend/src/wirefly/assets/icon.png desktop/windows/wirefly.ico
"""

import sys

from PIL import Image

Image.open(sys.argv[1]).convert("RGBA").save(sys.argv[2], sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
