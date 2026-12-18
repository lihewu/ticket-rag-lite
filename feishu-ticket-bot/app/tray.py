"""Read-only KB reminders. The worker never touches Feishu or posts feedback."""
import hashlib
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time

from PyQt5.QtCore import QTimer, QUrl, QLockFile, Qt
from PyQt5.QtGui import QCursor, QDesktopServices
from PyQt5.QtNetwork import QLocalServer, QLocalSocket
from PyQt5.QtWidgets import QApplication, QFileDialog, QMenu, QSystemTrayIcon

from app.config import BASE, STATE
from app.preview import read_events
from app.workbench import Workbench
from app.desk_style import icon
from app.kb.rag_client import RagClient
from app.scheduler import CHINA


def summary_text(s):
    return (f"待打标 {s['pending_tickets']} · 草稿 {s['pending_drafts']} · 待复核 {s['pending_reviews']}"
            + (" · 可校准" if s["calibration_ready"] else ""))


def wake(window):
    """Restore without replaying, even during a worker job or a file dialog."""
    target = QApplication.activeModalWidget() or window
    if target.isMinimized():
        target.setWindowState(target.windowState() & ~Qt.WindowMinimized)
    target.show()
    if not target.isMaximized():
        screens = QApplication.screens()
        title = target.frameGeometry().adjusted(15, 8, -15, 0)
        title.setHeight(24)
        if screens and not any(s.availableGeometry().intersected(title).width() >= 60 for s in screens):
            area = QApplication.primaryScreen().availableGeometry()
            target.move(area.center() - target.rect().center())
    target.raise_()
    target.activateWindow()


def connect_clicks(tray, window, overview):
    # On Windows the first click can precede DoubleClick. Never let the popup steal focus.
    delay = QTimer(tray)
    delay.setSingleShot(True)
    delay.timeout.connect(lambda: overview.popup(QCursor.pos()))

    def activate(reason):
        delay.stop()
        if reason == QSystemTrayIcon.DoubleClick:
            overview.hide()
            wake(window)
        elif reason == QSystemTrayIcon.Trigger:
            delay.start(QApplication.doubleClickInterval() + 60)

    tray.activated.connect(activate)
    return delay


def listen_for_wake(name, window):
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.UserAccessOption)

    def incoming():
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        wake(window)

    server.newConnection.connect(incoming)
    # Restricted desktops may deny local pipes. The tray must still work.
    server.listen(name)
    return server


def run_tray(cfg):
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    if not QSystemTrayIcon.isSystemTrayAvailable():
        raise RuntimeError("系统托盘不可用")
    app.setQuitOnLastWindowClosed(False)
    STATE.mkdir(exist_ok=True)
    # A directory junction and its target share one lock and one wake channel.
    channel = "ticket-desk-" + hashlib.sha256(str(STATE.resolve()).lower().encode()).hexdigest()[:24]
    lock = QLockFile(str(STATE / "tray.lock"))
    if not lock.tryLock(0):
        peer = QLocalSocket()
        peer.connectToServer(channel)
        if peer.waitForConnected(1000):
            peer.disconnectFromServer()
            return 0
        from PyQt5.QtWidgets import QMessageBox
        QMessageBox.information(None, "工单助手", "已有实例未响应。若刚完成升级，请先右键退出旧版托盘再启动。")
        return 1
    window = Workbench()
    area = app.primaryScreen().availableGeometry()
    window.resize(min(window.width(), area.width() - 30), min(window.height(), area.height() - 60))
    server = listen_for_wake(channel, window)
    tray = QSystemTrayIcon(window.windowIcon())
    tray.setToolTip("工单观察工具 · Dry-Run")
    menu = QMenu()
    menu.addAction("打开工单工作台", lambda: wake(window))
    menu.setDefaultAction(menu.actions()[0])
    if not server.isListening():
        menu.addAction("重复启动唤醒不可用，请双击托盘").setEnabled(False)
    menu.addAction("观察模式 · 无飞书发送权限").setEnabled(False)
    label = menu.addAction("正在读取本机知识库")
    label.setEnabled(False)
    overview = QMenu()
    overview.addAction("本地回放  ·  Dry-Run").setEnabled(False)
    numbers = overview.addAction("正在回放…")
    numbers.setEnabled(False)
    overview.addAction(label)
    overview.addSeparator()
    overview.addAction(menu.defaultAction())
    connect_clicks(tray, window, overview)
    window.open_kb.connect(lambda: QDesktopServices.openUrl(QUrl(BASE + "/ui")))
    menu.addAction("打开工单知识台", lambda: window.open_kb.emit())
    tray.setContextMenu(menu)
    kb = cfg["rag_kb"]
    schedule = kb["reminder_schedule"]
    worker = ThreadPoolExecutor(max_workers=2)
    preview = None
    source = ""
    future = notified = None
    failed = False

    def status():
        with closing(RagClient(kb)) as client:
            return client.status()

    def poll():
        nonlocal future
        if future is None:
            future = worker.submit(status)

    def replay(path=None):
        nonlocal preview, source
        wake(window)
        if preview is not None:
            return
        source = "脱敏快照" if path else "合成样例"
        if pause.isChecked():
            source += " · 仅待办"
        window.busy(True)
        numbers.setText("正在回放…")
        for action in (demo, choose):
            action.setEnabled(False)
        preview = worker.submit(read_events, path, pause.isChecked())

    def select_file():
        wake(window)
        if preview is not None:
            return
        path, _ = QFileDialog.getOpenFileName(window, "请选择已脱敏的本地快照", str(STATE),
                                             "脱敏快照 (*.tickets.jsonl)")
        if path:
            replay(path)

    def show_result():
        nonlocal preview
        if preview is None or not preview.done():
            return
        try:
            events = preview.result()
        except Exception:
            window.display([], "回放中断，请检查快照格式、配置和文件权限。")
            numbers.setText("回放中断")
            app.beep()
        else:
            stamp = datetime.now(CHINA).strftime("%H:%M:%S")
            window.display(events, f"{source}   ·   {stamp} 回放完成")
            numbers.setText("快照 {}  ·  待办 {}  ·  预览 {}".format(
                *(item.text() for item in window.counts[:3])))
        finally:
            preview = None
            window.busy(False)
            for action in (demo, choose):
                action.setEnabled(True)

    def collect():
        show_result()
        nonlocal future, notified, failed
        if future is None or not future.done():
            return
        try:
            s = future.result()
            text = summary_text(s)
            window.set_status(s)
            tray.setIcon(window.windowIcon() if s["status"] == "ok" else icon("alert", "white", "#d46223"))
            failed = False
            now = datetime.now(CHINA)
            if (now.isoweekday() <= 5 and now.time() >= time.fromisoformat(schedule["daily_time"])
                    and notified != now.date() and any(s[k] for k in
                    ("pending_tickets", "pending_drafts", "pending_reviews", "calibration_ready"))):
                title = "每周知识复核" if now.isoweekday() == schedule["weekly_day"] else "工单提醒"
                tray.showMessage(title, text)
                notified = now.date()
        except Exception:
            text = "本机知识库异常，请检查服务"
            window.set_status(None)
            tray.setIcon(icon("alert", "white", "#d46223"))
            if not failed:
                tray.showMessage("观察模式", text, QSystemTrayIcon.Warning)
                app.beep()
            failed = True
        finally:
            future = None
        label.setText(text)
        tray.setToolTip("工单观察工具 · " + text)

    menu.addAction("刷新计数", poll)
    menu.addSeparator()
    pause = menu.addAction("暂停后续首响预览（仅待办）")
    pause.setCheckable(True)
    pause.toggled.connect(window.pause.setChecked)
    window.pause.toggled.connect(pause.setChecked)
    demo = menu.addAction("回放合成工单", lambda: replay())
    choose = menu.addAction("打开脱敏快照…", select_file)
    menu.addSeparator()
    menu.addAction("退出", app.quit)
    window.refresh.connect(poll)
    window.demo.connect(replay)
    window.choose.connect(select_file)
    tray.show()
    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(int(kb["summary_poll_minutes"] * 60000))
    reader = QTimer()
    reader.timeout.connect(collect)
    reader.start(500)
    poll()
    QTimer.singleShot(0, replay)
    try:
        return app.exec_()
    finally:
        server.close()
        tray.hide()
        worker.shutdown(wait=False)
        lock.unlock()
