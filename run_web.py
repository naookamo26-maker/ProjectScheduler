"""Web 版の起動用ショートスクリプト。`python run_web.py` で起動する（exe の入口もこれ）。"""

import sys

from webapp.main import main

if __name__ == "__main__":
    sys.exit(main())
