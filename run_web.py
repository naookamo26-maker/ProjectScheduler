"""Web 版の起動用ショートスクリプト。`python run_web.py` で起動する（開発中。配布の主は run_gui.py）。"""

import sys

from webapp.main import main

if __name__ == "__main__":
    sys.exit(main())
