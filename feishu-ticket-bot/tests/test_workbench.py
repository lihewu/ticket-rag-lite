"""Exercise the desktop paths without an actual tray icon, Feishu or KB traffic."""
import os
import sys
from uuid import uuid4

import pytest

from app.ai.quality_gate import Decision
from app.kb.rag_client import RagClient
from app.orchestrator import Preview
from app.preview import read_events

pytest.importorskip("PyQt5")
from PyQt5.QtCore import Qt
from PyQt5.QtNetwork import QLocalSocket
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from app.tray import connect_clicks, listen_for_wake
from app.workbench import Workbench


@pytest.fixture(scope="module")
def app():
    if sys.platform != "win32":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    return qt


@pytest.fixture
def desk(app):
    widget = Workbench()
    widget.setAttribute(Qt.WA_DontShowOnScreen)
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_filtered_selection_and_no_raw_text(desk, monkeypatch):
    monkeypatch.setattr(RagClient, "lookup", lambda *args: Decision("review"))
    events = read_events()
    desk.display(events, "合成样例")
    assert [n.text() for n in desk.counts] == ["19", "13", "7", "0"]
    assert desk.current_reply == events[1].reply
    desk.nav.button(2).click()
    assert desk.table.rowCount() == 7
    desk.search.setText("网关")
    assert desk.table.rowCount() == 1
    assert desk.table.item(0, 0).text() == "02"
    assert "502" not in desk.reply.text()
    desk.nav.button(3).click()
    assert not desk.current_reply and not desk.copy.isEnabled()
    desk.display(read_events(paused=True), "仅待办")
    assert not desk.search.text()
    assert desk.counts[2].text() == "0"
    assert not desk.copy.isEnabled()


def test_problem_rows_and_failure_clear_old_details(desk):
    desk.display([Preview("INVALID_SNAPSHOT"), Preview("PREVIEW_ONLY", "网关", reply="模拟",
                                                      kb_action="unavailable")], "测试")
    desk.nav.button(3).click()
    assert desk.table.rowCount() == 2
    desk.table.setCurrentCell(0, 0)
    assert not desk.copy.isEnabled()
    assert desk.state.text() == "格式无效"
    desk.display([], "回放中断")
    assert desk.table.rowCount() == 0
    assert desk.reply.text() == "未生成首响预览"
    desk.set_status(None)
    assert "不可用" in desk.health.text()


@pytest.mark.parametrize("state", ["minimized", "closed", "busy"])
def test_double_click_restores_without_replay(desk, app, state):
    tray, popup = QSystemTrayIcon(), QMenu()
    delay = connect_clicks(tray, desk, popup)
    calls = []
    desk.demo.connect(lambda: calls.append(True))
    desk.display([Preview("PREVIEW_ONLY", reply="保留选择"), Preview("DUPLICATE")], "合成样例")
    desk.show()
    desk.table.setCurrentCell(1, 0)
    if state == "minimized":
        desk.showMinimized()
    else:
        desk.busy(state == "busy")
        desk.close()
    app.processEvents()
    tray.activated.emit(QSystemTrayIcon.Trigger)
    assert delay.isActive()
    tray.activated.emit(QSystemTrayIcon.DoubleClick)
    app.processEvents()
    assert not delay.isActive()
    assert desk.isVisible() and not desk.isMinimized()
    assert desk.table.currentRow() == 1
    assert not calls


def test_second_launch_signals_existing_desk(desk):
    name = "desk-test-" + uuid4().hex
    server = listen_for_wake(name, desk)
    try:
        socket = QLocalSocket()
        socket.connectToServer(name)
        assert socket.waitForConnected(1000)
        socket.disconnectFromServer()
        for _ in range(50):
            QTest.qWait(10)
            if desk.isVisible():
                break
        assert desk.isVisible()
    finally:
        server.close()
