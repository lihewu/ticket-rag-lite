"""Read-only KB reminders. The worker never touches Feishu or posts feedback."""
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time

from PyQt5.QtCore import QTimer, QUrl, QLockFile
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon

from PyQt5.QtWidgets import QFileDialog, QPlainTextEdit, QLabel, QVBoxLayout, QWidget
from app.config import BASE, STATE
from app.preview import read_previews
from app.kb.rag_client import RagClient
from app.scheduler import CHINA


def summary_text(s):
    return (f"待打标 {s['pending_tickets']} · 草稿 {s['pending_drafts']} · 待复核 {s['pending_reviews']}"
            + (" · 可校准" if s["calibration_ready"] else ""))


def run_tray(cfg):
    app = QApplication(sys.argv[:1])
    if not QSystemTrayIcon.isSystemTrayAvailable():
        raise RuntimeError("系统托盘不可用")
    app.setQuitOnLastWindowClosed(False)
    STATE.mkdir(exist_ok=True)
    lock = QLockFile(str(STATE / "tray.lock"))
    if not lock.tryLock(0):
        return 0
    tray = QSystemTrayIcon(app.style().standardIcon(QStyle.SP_FileDialogInfoView))
    menu = QMenu()
    menu.addAction("观察模式 · 无飞书发送权限").setEnabled(False)
    label = menu.addAction("正在读取本机知识库")
    label.setEnabled(False)
    menu.addAction("打开工单知识台", lambda: QDesktopServices.openUrl(QUrl(BASE + "/ui")))
    tray.setContextMenu(menu)
    kb = cfg["rag_kb"]
    schedule = kb["reminder_schedule"]
    worker = ThreadPoolExecutor(max_workers=2)
    window = QWidget()
    window.setWindowTitle("飞书工单观察台 · Dry-Run")
    window.resize(850, 580)
    layout = QVBoxLayout(window)
    heading = QLabel()
    heading.setStyleSheet("font-size:16px;font-weight:bold;color:#09675d;padding:12px")
    body = QPlainTextEdit()
    body.setReadOnly(True)
    body.setStyleSheet("font-size:14px;padding:12px;color:#152f30;background:#f4f8f7")
    layout.addWidget(heading)
    layout.addWidget(body)
    layout.addWidget(QLabel("仅回放本地快照，不读取飞书，不发送消息。关闭窗口后托盘继续运行。"))
    preview = None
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
        nonlocal preview
        if preview is not None:
            return
        heading.setText("正在回放本地快照…")
        body.clear()
        window.show()
        window.raise_()
        preview = worker.submit(read_previews, path, pause.isChecked())

    def select_file():
        path, _ = QFileDialog.getOpenFileName(None, "请选择已脱敏的本地快照", str(STATE),
                                             "脱敏快照 (*.tickets.jsonl)")
        if path:
            replay(path)

    def show_result():
        nonlocal preview
        if preview is None or not preview.done():
            return
        try:
            title, text = preview.result()
            heading.setText(title)
            body.setPlainText(text)
        except Exception:
            heading.setText("回放中断，请检查快照格式、配置和文件权限。")
            app.beep()
        finally:
            preview = None

    def collect():
        show_result()
        nonlocal future, notified, failed
        if future is None or not future.done():
            return
        try:
            s = future.result()
            text = summary_text(s)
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
    pause = menu.addAction("暂停下一轮首响预览（仅待办）")
    pause.setCheckable(True)
    menu.addAction("回放合成工单", lambda: replay())
    menu.addAction("打开脱敏快照…", select_file)
    menu.addSeparator()
    menu.addAction("退出", app.quit)
    tray.activated.connect(lambda reason: replay() if reason == QSystemTrayIcon.DoubleClick else None)
    tray.show()
    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(int(kb["summary_poll_minutes"] * 60000))
    reader = QTimer()
    reader.timeout.connect(collect)
    reader.start(500)
    poll()
    try:
        return app.exec_()
    finally:
        tray.hide()
        worker.shutdown(wait=False)
        lock.unlock()
