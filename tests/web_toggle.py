"""トグルスイッチ（プロジェクトの内容を変えるチェックボックス）の確かめ方。画面テストで共有する。"""

# 押した直後から 1.5 秒、コマごとの checked と背景の色を記録する
RECORD = """(sel) => { window.__toggleLog = []; const t0 = performance.now();
  const tick = () => { const e = document.querySelector(sel);
    if (e) window.__toggleLog.push([e.checked, getComputedStyle(e).backgroundColor]);
    if (performance.now() - t0 < 1500) requestAnimationFrame(tick); };
  requestAnimationFrame(tick); }"""


def click_and_check(page, selector, expected):
    """トグルを押して、押した後の値（expected）から一度も逆に戻らず、最後の背景がオン・オフの色であることを確かめる。"""
    page.evaluate(RECORD, selector)
    page.click(selector)
    page.wait_for_timeout(1600)
    log = page.evaluate("window.__toggleLog")
    states = [checked for checked, _bg in log]
    first = states.index(expected) if expected in states else None
    assert first is not None and all(s == expected for s in states[first:]), states
    # 最後の色は、待ち終えた時点の値で見る（重い再計算の間はコマが間引かれ、記録の最後が色の切り替えの途中のことがある）
    on, off = page.evaluate("""() => { const probe = document.createElement('div'); document.body.appendChild(probe);
      probe.style.background = 'var(--accent)'; const on = getComputedStyle(probe).backgroundColor;
      probe.style.background = 'var(--border-strong)'; const off = getComputedStyle(probe).backgroundColor;
      probe.remove(); return [on, off]; }""")
    want = on if expected else off
    page.wait_for_function("([sel, want]) => getComputedStyle(document.querySelector(sel)).backgroundColor === want",
                           arg=[selector, want], timeout=5000)
