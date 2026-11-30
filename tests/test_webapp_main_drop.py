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


# -- 知らせの送り役（webapp/main.py の EventSender） -------------------------------------------------

def test_events_are_sent_from_another_thread_in_order_without_waiting():
    # 知らせる側（窓の UI スレッドなど）は、evaluate_js の終わりを待たない。送るのは専用のスレッドで、順番どおり
    import threading

    from webapp.main import EventSender

    release = threading.Event()
    sent = []
    threads = set()

    def slow_evaluate_js(script):
        threads.add(threading.current_thread().name)
        release.wait(5)  # UI スレッドが止まっているあいだ、JS の結果が戻らない状況のまね
        sent.append(script)

    sender = EventSender(slow_evaluate_js)
    for n in range(3):
        sender({"seq": n, "type": "close_requested"})  # 待たずに戻る
    assert sent == []
    release.set()
    sender.stop()
    sender._thread.join(5)
    assert [s.count('"seq": %d' % n) for n, s in enumerate(sent)] == [1, 1, 1]
    assert threads == {"event-sender"} and threading.current_thread().name not in threads


def test_an_error_while_sending_does_not_stop_the_next_events():
    from webapp.main import EventSender

    sent = []

    def flaky(script):
        if not sent:
            sent.append("failed")
            raise RuntimeError("window is closing")
        sent.append(script)

    sender = EventSender(flaky)
    sender({"seq": 1})
    sender({"seq": 2})
    sender.stop()
    sender._thread.join(5)
    assert sent[0] == "failed" and '"seq": 2' in sent[1]
