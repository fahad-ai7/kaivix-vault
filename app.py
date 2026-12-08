from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import re
import sys
import subprocess
from threading import Event

from PySide6.QtCore import QLockFile, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPushButton, QScrollArea, QSplitter, QStackedWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QStyle,
)
from documents import DocumentDialog
from vault import Vault

ROLE = Qt.ItemDataRole.UserRole
DOCS = {".pdf",".doc",".docx",".odt",".rtf",".txt",".md",".ppt",".pptx",".xls",".xlsx",".csv",".ods",".odp",".epub"}


def label(text, style=None):
    obj = QLabel(text)
    obj.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        obj.setObjectName(style)
    return obj


def button(text, slot, style=None):
    obj = QPushButton(text)
    obj.clicked.connect(slot)
    if style:
        obj.setObjectName(style)
    return obj


def display_time(value):
    return datetime.fromisoformat(value).astimezone().strftime("%d %b %Y, %H:%M")


def search_terms(text):
    text = text.casefold().strip()
    period = None
    for phrase in ("last week", "today", "yesterday"):
        if phrase in text:
            period = phrase
            text = text.replace(phrase, " ")
            break
    words = re.findall(r"[^\W_]+", text)
    suffix = ".pdf" if any(s in {"pdf","pdfs"} for s in words) else None
    terms = ["downloads" if w == "downloaded" else w for w in words
             if w not in {"pdf","pdfs","i","my","from","in","the","that","files"}]
    return terms, suffix, period


def query_items(db, scope, root, query, limit):
    terms, suffix, period = search_terms(query)
    clauses, params = [], []
    if root:
        clauses.append("i.root=?")
        params.append(root)
    if scope == "Missing originals":
        clauses.append("i.present=0")
    if scope == "PDFs" or suffix:
        clauses.append("i.folder=0 AND lower(i.path) LIKE '%.pdf'")
    if scope == "Documents":
        clauses.append("i.folder=0 AND ("+" OR ".join("lower(i.path) LIKE ?" for _ in DOCS)+")")
        params.extend("%"+s for s in sorted(DOCS))
    for word in terms:
        clauses.append("""(instr(lower(i.path),?) OR EXISTS(
            SELECT 1 FROM events e WHERE e.item=i.id AND instr(lower(e.path),?)))""")
        params.extend([word,word])
    if period:
        today = date.today()
        end = today + timedelta(days=1)
        start = today
        if period == "yesterday":
            start, end = today-timedelta(days=1), today
        elif period == "last week":
            end = today-timedelta(days=today.weekday())
            start = end-timedelta(days=7)
        clauses.append("""EXISTS(SELECT 1 FROM events e WHERE e.item=i.id AND
            date(e.moment,'localtime') >= ? AND date(e.moment,'localtime') < ?)""")
        params.extend([start.isoformat(),end.isoformat()])
    where = " WHERE "+" AND ".join(clauses) if clauses else ""
    return list(db.execute("SELECT i.* FROM items i"+where+" ORDER BY i.present DESC, i.folder DESC, i.path COLLATE NOCASE LIMIT ?", (*params,limit+1)))


class Window(QMainWindow):
    def __init__(self, vault):
        super().__init__()
        self.vault = vault
        self.settings = QSettings("Kaivix", "Vault")
        self.accounts = {}
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.deletion_prompt = False
        self.reload_locations = False
        self.stop = Event()
        self.limit = 300
        self.row = None
        self.cache = {}
        self.setWindowTitle("Kaivix Vault")
        self.resize(1180, 740)
        host = QWidget()
        self.setCentralWidget(host)
        outer = QVBoxLayout(host)
        outer.setContentsMargins(0,0,0,0)
        outer.setSpacing(0)
        shell = QSplitter()
        outer.addWidget(shell,1)
        aside = QFrame()
        aside.setObjectName("sidebar")
        left = QVBoxLayout(aside)
        left.setContentsMargins(16,24,16,18)
        brand = QHBoxLayout()
        brand.addWidget(label("K", "monogram"))
        brand.addWidget(label("Kaivix Vault", "brand"))
        brand.addStretch()
        left.addLayout(brand)
        left.addSpacing(20)
        left.addWidget(label("Library", "group"))
        self.navigation = QListWidget()
        self.navigation.setAccessibleName("File collections")
        self.navigation.addItems(["All items","Documents","PDFs","Missing originals"])
        self.navigation.setFixedHeight(155)
        left.addWidget(self.navigation)
        left.addSpacing(10)
        left.addWidget(label("Tracked locations","group"))
        self.roots = QListWidget()
        self.roots.setAccessibleName("Tracked folders")
        left.addWidget(self.roots,1)
        self.pause_btn=button("Pause tracking",self.toggle_pause)
        self.pause_btn.hide()
        left.addWidget(self.pause_btn)
        self.add_btn = button("+  Add folder",self.choose_root,"primary")
        left.addWidget(self.add_btn)
        self.files_btn = button("Add files…",self.choose_files)
        left.addWidget(self.files_btn)
        left.addSpacing(12)
        theme_line = QHBoxLayout()
        theme_line.addWidget(label("Appearance"))
        self.theme = QComboBox()
        self.theme.addItems(["Light","Dark"])
        self.theme.setCurrentText(self.settings.value("theme","Light"))
        theme_line.addWidget(self.theme)
        left.addLayout(theme_line)
        shell.addWidget(aside)
        center = QWidget()
        mid = QVBoxLayout(center)
        mid.setContentsMargins(24,21,24,16)
        mid.setSpacing(13)
        heading = QHBoxLayout()
        self.title = label("All items","title")
        heading.addWidget(self.title,1)
        self.scan_btn = button("Sync now",self.scan)
        heading.addWidget(self.scan_btn)
        mid.addLayout(heading)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search names, old paths, or “PDFs last week”")
        self.search.setAccessibleName("Search files and history")
        self.search.setClearButtonEnabled(True)
        mid.addWidget(self.search)
        self.pages = QStackedWidget()
        self.table = QTableWidget(0,3)
        self.table.setHorizontalHeaderLabels(["Name","Location","Saved copy"])
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(37)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.pages.addWidget(self.table)
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.addStretch()
        self.empty_title = label("Add your first files","section")
        self.empty_text = label("Choose individual documents or add a whole folder.","muted")
        self.empty_text.setWordWrap(True)
        self.empty_btn = button("Choose files…",self.choose_files,"primary")
        for w in (self.empty_title,self.empty_text,self.empty_btn):
            el.addWidget(w,alignment=Qt.AlignmentFlag.AlignCenter)
        el.addStretch()
        self.pages.addWidget(empty)
        mid.addWidget(self.pages,1)
        self.more = button("Show more",self.show_more)
        mid.addWidget(self.more)
        shell.addWidget(center)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        detail = QFrame()
        detail.setObjectName("inspector")
        ins = QVBoxLayout(detail)
        ins.setContentsMargins(15,23,15,15)
        ins.setSpacing(9)
        ins.addWidget(label("Details","group"))
        self.name = label("Select an item","section")
        self.name.setWordWrap(True)
        ins.addWidget(self.name)
        self.path = label("","muted")
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ins.addWidget(self.path)
        self.open_btn = button("Open original",self.open_original,"primary")
        self.reveal_btn = button("Show in folder",self.reveal)
        self.path_btn = button("Copy original path",self.copy_path)
        self.preview_btn = button("Read / ask about document",self.preview)
        self.restore_btn = button("Restore saved copy…",self.restore)
        for w in (self.open_btn,self.reveal_btn,self.path_btn,self.preview_btn,self.restore_btn):
            ins.addWidget(w)
        self.delete_btn = button("Delete from Vault…", self.confirm_delete)
        ins.addWidget(self.delete_btn)
        ins.addSpacing(14)
        ins.addWidget(label("History","section"))
        self.history = QLabel()
        self.history.setTextFormat(Qt.TextFormat.PlainText)
        self.history.setWordWrap(True)
        self.history.setAlignment(Qt.AlignmentFlag.AlignTop)
        ins.addWidget(self.history)
        ins.addStretch()
        self.resume_btn = button("Resume saving",self.resume_copy)
        ins.addWidget(self.resume_btn)
        scroll.setWidget(detail)
        shell.addWidget(scroll)
        shell.setSizes([218,648,290])
        shell.setStretchFactor(1,1)
        self.status = label("","status")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.refresh)
        self.search.textChanged.connect(self.changed_query)
        self.navigation.itemClicked.connect(self.pick_scope)
        self.navigation.itemActivated.connect(self.pick_scope)
        self.roots.itemClicked.connect(self.pick_root)
        self.roots.itemActivated.connect(self.pick_root)
        self.table.itemSelectionChanged.connect(self.select)
        self.table.cellClicked.connect(self.click_name)
        self.table.cellActivated.connect(self.activate_item)
        self.theme.currentTextChanged.connect(self.apply_theme)
        self.shortcut = QShortcut(QKeySequence("Ctrl+F"),self)
        self.shortcut.activated.connect(self.search.setFocus)
        self.scope, self.root = "All items", None
        self.navigation.setCurrentRow(0)
        self.navigation.currentRowChanged.connect(self.nav_key)
        self.roots.currentRowChanged.connect(self.root_key)
        self.apply_theme()
        self.refresh_roots()
        self.refresh()
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.finished)
        self.poll.start(120)
        self.periodic = QTimer(self)
        self.periodic.timeout.connect(self.scan)
        self.periodic.start(30000)
        QTimer.singleShot(250,self.scan)

    def apply_theme(self,*_):
        dark = self.theme.currentText()=="Dark"
        bg, panel, rail, ink, muted, line, blue, selected = (
          ("#131c2a","#1c2839","#182334","#eff4fc","#adbed3","#35465d","#225fc7","#284a72") if dark else
          ("#ffffff","#ffffff","#f1f5fb","#17283d","#52657b","#d4deea","#1555b1","#dceaff"))
        self.settings.setValue("theme", self.theme.currentText())
        palette = QPalette()
        for role, color in (("Window",bg),("WindowText",ink),("Base",panel),("Text",ink),
                ("Button",panel),("ButtonText",ink),("Highlight",selected),("HighlightedText",ink),
                ("PlaceholderText",muted),("ToolTipBase",panel),("ToolTipText",ink)):
            palette.setColor(getattr(QPalette.ColorRole,role),QColor(color))
        QApplication.instance().setPalette(palette)
        QApplication.instance().setStyleSheet(f"""
        QWidget {{font-family:'Segoe UI', sans-serif;font-size:14px;color:{ink};}}
        QMainWindow,QDialog,QStackedWidget,QScrollArea {{background:{bg};}}
        QFrame#sidebar,QListWidget {{background:{rail};}}
        QFrame#inspector {{background:{panel};}}
        QLabel#brand,QLabel#section {{font-size:18px;font-weight:600;}}
        QLabel#title {{font-size:26px;font-weight:600;}}
        QLabel#group,QLabel#muted,QLabel#status {{color:{muted};}}
        QLabel#status {{padding:7px 16px;background:{rail};border-top:1px solid {line};}}
        QLabel#monogram {{background:{blue};color:white;border-radius:6px;padding:4px 9px;font-weight:700;}}
        QPushButton,QComboBox,QLineEdit,QPlainTextEdit {{background:{panel};border:1px solid {line};border-radius:5px;padding:7px;}}
        QPushButton:hover,QPushButton:focus,QLineEdit:focus {{border:1px solid {blue};}}
        QPushButton#primary {{background:{blue};color:white;border-color:{blue};font-weight:600;}}
        QPushButton:disabled,QPushButton#primary:disabled {{color:{muted};background:{rail};border-color:{line};}}
        QListWidget,QTableWidget,QScrollArea {{border:0;}}
        QListWidget::item {{padding:8px;border-radius:5px;}}
        QListWidget::item:selected,QTableWidget::item:selected {{background:{selected};color:{ink};}}
        QHeaderView::section {{background:{rail};color:{muted};border:0;padding:7px;text-align:left;}}
        QSplitter::handle {{background:{line};width:1px;}}
        """)

    def refresh_roots(self):
        self.roots.blockSignals(True)
        self.roots.clear()
        with self.vault.db() as db:
            for r in db.execute("SELECT * FROM roots ORDER BY path"):
                item = QListWidgetItem((Path(r["path"]).name or r["path"]) + (" · paused" if r["paused"] else ""))
                item.setToolTip(r["path"])
                item.setData(ROLE,(r["id"],r["path"]))
                self.roots.addItem(item)
                if r["id"]==self.root:
                    self.roots.setCurrentItem(item)
        self.roots.blockSignals(False)

    def nav_key(self, index):
        if index>=0:
            self.pick_scope(self.navigation.item(index))

    def root_key(self, index):
        if index>=0:
            self.pick_root(self.roots.item(index))

    def pick_scope(self,item):
        self.scope,self.root=item.text(),None
        self.roots.clearSelection()
        self.pause_btn.hide()
        self.title.setText(self.scope)
        self.limit=300
        self.refresh()

    def pick_root(self,item):
        self.scope="All items"
        self.root,_=item.data(ROLE)
        self.navigation.clearSelection()
        self.title.setText(item.text())
        self.pause_btn.show()
        self.pause_btn.setText("Resume tracking" if item.text().endswith(" · paused") else "Pause tracking")
        self.limit=300
        self.refresh()

    def toggle_pause(self):
        if not self.root or self.job:
            return
        with self.vault.db() as db:
            db.execute("UPDATE roots SET paused=1-paused WHERE id=?", (self.root,))
        self.refresh_roots()
        self.pick_root(self.roots.currentItem())
        self.status.setText("Tracking preference saved.")
        self.scan()

    def changed_query(self):
        self.limit=300
        self.debounce.start(180)

    def show_more(self):
        self.limit+=300
        self.refresh()

    def refresh(self):
        selected=self.row["id"] if self.row else None
        with self.vault.db() as db:
            rows=query_items(db,self.scope,self.root,self.search.text(),self.limit)
        self.cache={r["id"]:r for r in rows[:self.limit]}
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(len(self.cache))
        self.table.clearSelection()
        for i,r in enumerate(self.cache.values()):
            p=Path(r["path"])
            state="Removed" if not r["keep"] else ("Folder" if r["folder"] else ("Saved" if r["blob"] else "Pending"))
            for j,txt in enumerate((p.name or str(p),str(p.parent),state)):
                cell=QTableWidgetItem(txt)
                cell.setData(ROLE,r["id"])
                if j==0:
                    code=QStyle.StandardPixmap.SP_DirClosedIcon if r["folder"] else QStyle.StandardPixmap.SP_FileIcon
                    cell.setIcon(self.style().standardIcon(code))
                cell.setToolTip(r["path"] if j!=2 else state)
                if j==0 and r["folder"] and r["present"]:
                    font=cell.font()
                    font.setUnderline(True)
                    cell.setFont(font)
                self.table.setItem(i,j,cell)
            if selected==r["id"]:
                self.table.selectRow(i)
        self.table.blockSignals(False)
        self.more.setVisible(len(rows)>self.limit)
        self.pages.setCurrentIndex(0 if rows else 1)
        first=self.roots.count()==0
        self.empty_title.setText("Add your first files" if first else "No matching items")
        self.empty_text.setText("Choose individual documents or add a whole folder." if first else "Try another search or sync the tracked folder.")
        self.empty_btn.setVisible(first)
        self.select()

    def select(self):
        cells=self.table.selectedItems()
        self.row=self.cache.get(cells[0].data(ROLE)) if cells else None
        r=self.row
        self.name.setText((Path(r["path"]).name or r["path"]) if r else "Select an item")
        location = self.roots.currentItem() if self.root else None
        if not r and location:
            self.name.setText(location.text())
        self.path.setText(r["path"] if r else (location.toolTip() if location else ""))
        self.delete_btn.setEnabled(bool((r or location) and not self.job))
        self.open_btn.setEnabled(bool(r and r["present"] and Path(r["path"]).exists()))
        self.open_btn.setText("Open original folder" if r and r["folder"] else "Open original")
        self.reveal_btn.setVisible(bool(r and not r["folder"]))
        self.reveal_btn.setEnabled(self.open_btn.isEnabled())
        self.path_btn.setEnabled(bool(r))
        self.preview_btn.setEnabled(bool(r and r["blob"]))
        self.restore_btn.setEnabled(bool(r and r["keep"] and (r["folder"] or r["blob"]) and not self.job))
        self.resume_btn.setVisible(bool(r and not r["keep"]))
        self.resume_btn.setEnabled(bool(r and not self.job))
        lines=[]
        if r:
            with self.vault.db() as db:
                for event in db.execute("SELECT * FROM events WHERE item=? ORDER BY id DESC LIMIT 40",(r["id"],)):
                    lines.append(f"{event['action']} · {display_time(event['moment'])}\n{event['path']}")
        self.history.setText("\n\n".join(lines))

    def click_name(self, row, col):
        if col==0 and self.row and self.row["folder"]:
            self.open_original()

    def activate_item(self, row, col):
        if self.row and (not self.row["folder"] or not QApplication.mouseButtons()):
            self.open_original()

    def open_original(self):
        if self.row:
            path=Path(self.row["path"])
            if not path.exists() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self.status.setText("The original could not be opened. Its saved copy is available separately.")

    def reveal(self):
        if self.row:
            path=Path(self.row["path"])
            if not path.is_file():
                self.status.setText("The original file is missing.")
                return
            try:
                if os.name=="nt":
                    subprocess.Popen(["explorer.exe", "/select,", str(path)])
                elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
                    raise OSError("Could not open the folder.")
            except OSError as exc:
                self.status.setText(str(exc))

    def copy_path(self):
        if self.row:
            QApplication.clipboard().setText(self.row["path"])
            self.status.setText("Original path copied.")

    def preview(self):
        if self.row and self.row["blob"]:
            try:
                copy = self.vault.blob_path(self.row["blob"])
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))
                return
            dlg=DocumentDialog(self,Path(self.row["path"]).name,copy,self.accounts)
            dlg.exec()

    def submit(self, message, func, *args):
        if self.job:
            return
        self.status.setText(message)
        self.job=self.pool.submit(func,*args)
        for b in (self.scan_btn,self.files_btn,self.add_btn,self.empty_btn,self.restore_btn,self.resume_btn,self.pause_btn,self.delete_btn):
            b.setEnabled(False)

    def sync_all(self):
        with self.vault.db() as db:
            roots=list(db.execute("SELECT * FROM roots WHERE paused=0"))
        if not roots:
            return "Tracking paused."
        errors=[]
        for r in roots:
            try:
                errors.extend(self.vault.scan(r["id"],self.stop.is_set))
            except OSError as exc:
                errors.append(str(exc))
        if not self.stop.is_set():
            self.vault.collect_unused()
        if errors:
            return f"Sync incomplete · {len(errors)} issue(s). {errors[0]}"
        return "Last synced "+datetime.now().strftime("%H:%M:%S")

    def scan(self):
        if self.roots.count() and not self.job and not self.deletion_prompt:
            self.submit("Checking tracked folders…",self.sync_all)

    def choose_files(self):
        if self.job:
            return
        patterns = " ".join("*"+ext for ext in sorted(DOCS))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add files to Vault", "", f"Documents and PDFs ({patterns});;All files (*)"
        )
        if not paths:
            return
        with self.vault.db() as db:
            roots = {Path(r["path"]): r["paused"] for r in db.execute("SELECT path,paused FROM roots")}
        selected, issues = [], []
        for filename in paths:
            try:
                path = Path(filename)
                if path.is_symlink() or not path.is_file():
                    raise ValueError("Choose a regular file.")
                path = path.resolve(strict=True)
                if path.is_relative_to(self.vault.home):
                    raise ValueError("Choose a file outside Vault storage.")
                owner = next((root for root in roots if path.is_relative_to(root)), None)
                if owner is not None and roots[owner]:
                    raise ValueError("Tracking is paused. Resume it in Tracked locations.")
                self.vault.add(path)
                if owner is None:
                    roots[path] = False
                selected.append(path)
            except (OSError, ValueError) as exc:
                issues.append(f"{filename}: {exc}")
        if selected:
            self.refresh_roots()
            self.navigation.setCurrentRow(1 if all(p.suffix.lower() in DOCS for p in selected) else 0)
            self.pick_scope(self.navigation.currentItem())
            self.search.setText(selected[0].name if len(selected)==1 else "")
            self.scan()
        if issues:
            QMessageBox.information(self, "Files requiring attention", "\n".join(issues))

    def choose_root(self):
        folder=QFileDialog.getExistingDirectory(self,"Choose a folder to keep in Vault")
        if folder:
            try:
                self.vault.add(folder)
                self.refresh_roots()
                self.scan()
            except (OSError,ValueError) as exc:
                QMessageBox.information(self,"Add folder",str(exc))

    def restore(self):
        if self.row:
            target=QFileDialog.getExistingDirectory(self,"Choose where to restore the saved copy")
            if target:
                self.submit("Restoring saved copy…",self.vault.restore,self.row["id"],target)

    def confirm_delete(self):
        if self.job:
            return
        if self.row:
            root_id, path, folder = self.row["root"], self.row["path"], self.row["folder"]
        elif self.root and self.roots.currentItem():
            root_id, path = self.roots.currentItem().data(ROLE)
            with self.vault.db() as db:
                folder = not db.execute("SELECT is_file FROM roots WHERE id=?", (root_id,)).fetchone()[0]
        else:
            return
        scope = "this folder and its saved contents" if folder else "this file"
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Delete from Vault")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"Delete {scope} from Vault?\n\n{path}")
        dialog.setInformativeText("This permanently removes the saved copy and its history. "
                                  "The original on your computer stays in place.")
        delete = dialog.addButton("Delete from Vault", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        self.deletion_prompt = True
        try:
            dialog.exec()
        finally:
            self.deletion_prompt = False
        if dialog.clickedButton() == delete:
            self.reload_locations = True
            self.submit("Deleting from Vault…", self.vault.delete_from_vault, root_id, path, folder)

    def resume_copy(self):
        if self.row and not self.row["keep"]:
            self.submit("Resuming saved copies…", self.vault.resume_copy, self.row["id"])

    def finished(self):
        if self.job and self.job.done():
            try:
                result=self.job.result()
                self.status.setText("Restored to "+str(result) if isinstance(result,Path) else result or "Finished.")
            except Exception as exc:
                self.status.setText(str(exc))
            self.job=None
            if self.reload_locations:
                self.reload_locations = False
                self.refresh_roots()
                if self.root and not self.roots.currentItem():
                    self.navigation.setCurrentRow(0)
                    self.pick_scope(self.navigation.item(0))
            for b in (self.add_btn,self.files_btn,self.scan_btn,self.empty_btn,self.pause_btn):
                b.setEnabled(True)
            self.refresh()

    def closeEvent(self,event):
        self.stop.set()
        if self.job and not self.job.done():
            self.periodic.stop()
            self.status.setText("Finishing the current operation before closing…")
            event.ignore()
            QTimer.singleShot(250,self.close)
            return
        self.pool.shutdown(wait=False)
        event.accept()


def main():
    app=QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("Kaivix Vault")
    base=Path(os.environ.get("LOCALAPPDATA") or Path.home()/".local"/"share")/"KaivixVault"
    base.mkdir(parents=True,exist_ok=True)
    lock=QLockFile(str(base/"vault.lock"))
    if not lock.tryLock(0):
        QMessageBox.information(None,"Kaivix Vault","Vault is already open with this library.")
        return 0
    window=Window(Vault(base))
    window.show()
    return app.exec()


if __name__=="__main__":
    sys.exit(main())
