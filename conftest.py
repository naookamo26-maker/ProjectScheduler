"""pytest共通設定。

- リポジトリルートを`sys.path`に入れ、`gui`/`webapp`/`project_scheduler`をテストから
  importできるようにする。
- オプション設定（webapp/settings.py）の保存先を一時フォルダに向ける。
  テストが、利用者の実際の設定ファイルを読み書きしないように。
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["PROJECT_SCHEDULER_SETTINGS"] = str(
    Path(tempfile.mkdtemp(prefix="pschedule_settings_")) / "ProjectScheduler.ini"
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
