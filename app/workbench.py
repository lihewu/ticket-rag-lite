"""Qt views consume only the safe Preview fields, never raw snapshots."""
from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPushButton, QScrollArea, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.desk_style import icon, stylesheet


STATES = {
    "PREVIEW_ONLY": "首响预览", "HUMAN_REPLIED": "人工已回复", "PROCESSING": "处理中",
    "WAITING_HUMAN": "等待人工", "OUT_OF_HOURS_TODO_ONLY": "非工作时段",
    "EXPIRED_TODO_ONLY": "已超时", "PAUSED_DRY_RUN": "预览已暂停",
    "UNVERIFIED_TODO_ONLY": "待人工确认", "IGNORED": "已忽略", "STALE": "快照乱序",
    "IDENTITY_CONFLICT": "身份冲突", "DUPLICATE": "重复快照", "INVALID_SNAPSHOT": "格式无效",
}
ACTIONS = {"review": "待人工参考", "cite": "可参考", "confirm_product": "待确认产品",
           "unavailable": "检索不可用", "clarify": "需补充信息"}
FILTERS = (
    ("全部快照", "desk", "#326cff", lambda e: True),
    ("本地待办", "task", "#8254dc", lambda e: bool(e.task)),
    ("首响预览", "reply", "#079882", lambda e: bool(e.reply)),
    ("异常记录", "alert", "#dd7326", lambda e: e.state in {
        "IDENTITY_CONFLICT", "INVALID_SNAPSHOT", "STALE"} or e.kb_action == "unavailable"),
)


def label(text="", role="", wrap=False):
    item = QLabel()
    item.setTextFormat(Qt.PlainText)
    item.setObjectName(role)
    item.setWordWrap(wrap)
    item.setText(text)
    return item


def button(text, glyph, role=""):
    btn = QPushButton(icon(glyph, "white" if role == "primary" else "#5785ef"), " " + text)
    btn.setObjectName(role)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setIconSize(QSize(18, 18))
    return btn


def panel(layout, stretch=0, role="panel", margin=16):
    frame = QFrame()
    frame.setObjectName(role)
    layout.addWidget(frame, stretch)
    box = QVBoxLayout(frame)
    box.setContentsMargins(margin, margin, margin, margin)
    box.setSpacing(12)
    return box


class Workbench(QWidget):
    open_kb = pyqtSignal()
    refresh = pyqtSignal()
    demo = pyqtSignal()
    choose = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setObjectName("desk")
        self.setWindowTitle("飞书工单助手 · Dry-Run")
        self.setWindowIcon(icon("reply", "white", "#3068f5"))
        self.resize(1140, 720)
        self.events = []
        self.current_reply = ""
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        rail = panel(root, role="rail", margin=14)
        rail.parentWidget().setFixedWidth(188)
        brand = QHBoxLayout()
        logo = label()
        logo.setPixmap(self.windowIcon().pixmap(32, 32))
        brand.addWidget(logo)
        brand.addWidget(label("飞书工单助手", "brand"), 1)
        rail.addLayout(brand)
        rail.addSpacing(18)
        rail.addWidget(label("  回放视图", "minor"))
        self.nav = QButtonGroup(self)
        for i, (name, glyph, _, _) in enumerate(FILTERS):
            btn = button("  " + name, glyph, "nav")
            btn.setCheckable(True)
            self.nav.addButton(btn, i)
            rail.addWidget(btn)
        self.nav.button(0).setChecked(True)
        self.nav.idClicked.connect(self.populate)
        rail.addStretch()
        self.health = label("正在检查知识库", "section")
        self.pending = label("正在读取本机摘要…", "minor", True)
        rail.addWidget(self.health)
        rail.addWidget(self.pending)
        kb = button("打开知识台", "book")
        kb.clicked.connect(self.open_kb)
        rail.addWidget(kb)
        theme = button("深色模式", "moon", "nav")
        theme.setCheckable(True)
        theme.toggled.connect(lambda dark: self.setStyleSheet(stylesheet(dark)))
        rail.addWidget(theme)

        main = QVBoxLayout()
        main.setContentsMargins(20, 18, 20, 14)
        main.setSpacing(15)
        root.addLayout(main, 1)
        bar = QHBoxLayout()
        bar.addWidget(label("工单工作台", "title"))
        bar.addSpacing(6)
        bar.addWidget(label("Dry-Run  ·  仅观察", "tag"))
        bar.addStretch()
        self.open_file = button("打开脱敏快照", "folder")
        self.run = button("回放合成工单", "play", "primary")
        self.open_file.clicked.connect(self.choose)
        self.run.clicked.connect(self.demo)
        bar.addWidget(self.open_file)
        bar.addWidget(self.run)
        main.addLayout(bar)
        cards = QHBoxLayout()
        self.counts = []
        for name, glyph, color, _ in FILTERS:
            box = panel(cards, 1, margin=13)
            row = QHBoxLayout()
            tile = label()
            tile.setPixmap(icon(glyph, "white", color).pixmap(34, 34))
            row.addWidget(tile)
            numbers = QVBoxLayout()
            numbers.setSpacing(1)
            numbers.addWidget(label(name, "minor"))
            count = label("—", "count")
            self.counts.append(count)
            numbers.addWidget(count)
            row.addSpacing(2)
            row.addLayout(numbers, 1)
            box.addLayout(row)
        main.addLayout(cards)

        columns = QHBoxLayout()
        main.addLayout(columns, 1)
        left = panel(columns, 6)
        toolbar = QHBoxLayout()
        self.caption = label("回放记录", "section")
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索模块或状态")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(188)
        self.search.textChanged.connect(self.populate)
        toolbar.addWidget(self.caption)
        toolbar.addStretch()
        toolbar.addWidget(self.search)
        left.addLayout(toolbar)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["序号", "业务模块", "观察结果"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(44)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 56)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setShowGrid(False)
        self.table.currentCellChanged.connect(self.details)
        left.addWidget(self.table, 1)
        self.empty = label("暂无记录", "minor")
        self.empty.setAlignment(Qt.AlignCenter)
        left.addWidget(self.empty, 1)

        right = panel(columns, 5)
        self.detail_title = label("快照详情", "section")
        right.addWidget(self.detail_title)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        scroll.setWidget(content)
        content.setAutoFillBackground(False)
        info = QVBoxLayout(content)
        info.setContentsMargins(0, 0, 6, 0)
        info.setSpacing(12)
        self.state = label("", "tag")
        info.addWidget(self.state, 0, Qt.AlignLeft)
        self.task = label(wrap=True)
        self.route = label("", "minor", True)
        info.addWidget(self.task)
        info.addWidget(self.route)
        info.addSpacing(3)
        info.addWidget(label("首响预览", "section"))
        self.reply = label("", "message", True)
        self.reply.setTextInteractionFlags(Qt.TextSelectableByMouse)
        info.addWidget(self.reply)
        info.addStretch()
        right.addWidget(scroll, 1)
        self.copy = button("复制回复", "copy")
        self.copy.clicked.connect(self.copy_reply)
        right.addWidget(self.copy, 0, Qt.AlignRight)
        self.notice = label("等待回放", "minor", True)
        left.addWidget(self.notice)

        bottom = QHBoxLayout()
        self.pause = QCheckBox("暂停后续首响预览")
        bottom.addWidget(self.pause)
        bottom.addStretch()
        bottom.addWidget(label("本地 BM25   ·   未接入飞书群   ·   发送 0 条", "minor"))
        check = button("刷新状态", "refresh")
        check.clicked.connect(self.refresh)
        bottom.addWidget(check)
        main.addLayout(bottom)
        self.setStyleSheet(stylesheet(False))
        self.populate()

    def set_status(self, summary):
        if summary is None:
            self.health.setText("知识库不可用")
            self.pending.setText("已保留本地引导模板")
            return
        self.health.setText("知识库在线" if summary["status"] == "ok" else "知识库状态异常")
        self.pending.setText("待打标  {pending_tickets}     草稿  {pending_drafts}\n"
                             "待复核  {pending_reviews}\n共 {documents} 份文档".format(**summary))

    def busy(self, value):
        for widget in (self.open_file, self.run):
            widget.setDisabled(value)
        if value:
            self.notice.setText("正在回放本地快照…")

    def display(self, events, notice):
        self.events = events
        self.notice.setText(notice)
        self.nav.button(0).setChecked(True)
        self.search.clear()
        for count, (_, _, _, match) in zip(self.counts, FILTERS):
            count.setText(str(sum(match(e) for e in events)))
        self.populate()

    def populate(self):
        name, _, _, match = FILTERS[self.nav.checkedId()]
        query = self.search.text().strip().casefold()
        rows = [(i, e) for i, e in enumerate(self.events, 1)
                if match(e) and query in f"{e.module} {STATES.get(e.state, '')} {e.state}".casefold()]
        self.caption.setText(f"{name}  ·  {len(rows)}")
        self.table.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        self.empty.setText("无匹配记录" if self.events else "暂无快照")
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for j, (i, event) in enumerate(rows):
            for col, value in enumerate((f"{i:02}", event.module or "—", STATES.get(event.state, event.state))):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignCenter)
                if col == 0:
                    item.setData(Qt.UserRole, i - 1)
                elif col == 2:
                    item.setToolTip(event.state)
                    if event.reply or FILTERS[3][3](event):
                        item.setForeground(QColor("#079882" if event.reply else "#dd7326"))
                self.table.setItem(j, col, item)
        self.table.blockSignals(False)
        if rows:
            self.table.setCurrentCell(next((j for j, (_, e) in enumerate(rows) if e.reply), 0), 0)
        else:
            self.details(-1)

    def details(self, row):
        item = self.table.item(row, 0)
        index = item.data(Qt.UserRole) if item else None
        event = self.events[index] if index is not None else None
        self.detail_title.setText(f"{event.module or '快照详情'}   ·   #{index + 1:02}" if event else "快照详情")
        self.state.setVisible(bool(event))
        self.state.setText(STATES.get(event.state, event.state) if event else "")
        self.task.setText((event.task or "本次观察未新增待办。") if event else "选择左侧记录查看详情。")
        self.route.setText(f"{ACTIONS.get(event.kb_action, '无检索结果')}  ·  本条新增参考 {event.sources} 项"
                           if event else "")
        self.current_reply = event.reply if event else ""
        self.reply.setText(self.current_reply or "未生成首响预览")
        self.copy.setEnabled(bool(self.current_reply))
        self.copy.setText(" 复制回复")

    def copy_reply(self):
        if self.current_reply:
            QApplication.clipboard().setText(self.current_reply)
            self.copy.setText(" 已复制")
            QTimer.singleShot(1400, lambda: self.copy.setText(" 复制回复"))
