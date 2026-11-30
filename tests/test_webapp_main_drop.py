"""窓へのファイルのドロップ（webapp/main.py の dropped_project_path）のテスト。"""

import pytest

from webapp.main import dropped_project_path

pytestmark = pytest.mark.webapi


def test_the_first_pschedule_file_is_taken():
    event = {"dataTransfer": {"files": [
        {"name": "memo.txt", "pywebviewFullPath": r"C:\\work\\memo.txt"},
        {"name": "plan.PSCHEDULE", "pywebviewFullPath": r"C:\\work\\plan.PSCHEDULE"},
        {"name": "other.pschedule", "pywebviewFullPath": r"C:\\work\\other.pschedule"},
    ]}}
    assert dropped_project_path(event) == r"C:\\work\\plan.PSCHEDULE"


@pytest.mark.parametrize("event", [
    None, {}, {"dataTransfer": None}, {"dataTransfer": {"files": []}},
    {"dataTransfer": {"files": [{"name": "a.pschedule"}]}},  # 場所が付いていない（Python 側で受け取っていない）
    {"dataTransfer": {"files": [{"name": "a.xlsx", "pywebviewFullPath": "/x/a.xlsx"}]}},
])
def test_nothing_is_opened_without_a_project_file(event):
    assert dropped_project_path(event) is None
