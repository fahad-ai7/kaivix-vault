"""Read bounded excerpts for local preview and explicit provider requests."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from urllib import request, error

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QVBoxLayout,
)


def excerpt(path, suffix):
    worker = Path(__file__).with_name("preview_text.py")
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(worker), str(path), suffix],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=15, check=True, encoding="ascii",
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise ValueError("Preview stopped. The document could not be processed within the available resources.") from exc
    payload = json.loads(result.stdout)
    if "error" in payload:
        raise ValueError(payload["error"])
    return payload["text"]


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(provider, key, model=None, prompt=None):
    claude = provider == "Claude"
    host = "https://api.anthropic.com" if claude else "https://api.openai.com"
    headers = {"Content-Type": "application/json"}
    headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"} if claude else {"Authorization": "Bearer " + key})
    body = None
    endpoint = "/v1/models"
    if prompt is not None:
        if claude:
            endpoint = "/v1/messages"
            body = dict(model=model, max_tokens=1024, messages=[dict(role="user", content=prompt)])
        else:
            endpoint = "/v1/responses"
            body = dict(model=model, input=prompt, store=False, max_output_tokens=1600)
    req = request.Request(host + endpoint, headers=headers, data=json.dumps(body).encode() if body else None)
    try:
        with request.build_opener(NoRedirect()).open(req, timeout=45) as res:
            result = json.load(res)
    except error.HTTPError as exc:
        raise ValueError(f"{provider} returned HTTP {exc.code}. Check the key, model access and API balance.") from exc
    if body is None:
        return sorted(x["id"] for x in result["data"])
    parts = result["content"] if claude else [p for msg in result.get("output", []) for p in msg.get("content", [])]
    return "\n".join(p["text"] for p in parts if p.get("type") in {"text","output_text"}) or "The provider returned no text."


class DocumentDialog(QDialog):
    def __init__(self, parent, filename, copy, accounts):
        super().__init__(parent)
        self.accounts = accounts
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.setWindowTitle(filename)
        self.resize(650, 650)
        layout = QVBoxLayout(self)
        title = QLabel(filename)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setObjectName("section")
        layout.addWidget(title)
        layout.addWidget(QLabel("Saved text excerpt · editable before sending"))
        self.content = QPlainTextEdit()
        self.content.setPlaceholderText("No extractable text. You can enter text here.")
        layout.addWidget(self.content, 2)
        self.connect_button = QPushButton("Ask about this document…")
        layout.addWidget(self.connect_button)
        from PySide6.QtWidgets import QWidget
        self.form = QWidget()
        fields = QFormLayout(self.form)
        self.provider = QComboBox()
        self.provider.addItems(["OpenAI", "Claude"])
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Provider API key · held for this session")
        self.model = QComboBox()
        self.model.setEditable(True)
        self.models = QPushButton("Load models")
        line = QHBoxLayout()
        line.addWidget(self.model, 1)
        line.addWidget(self.models)
        self.question = QLineEdit("Summarize this excerpt.")
        fields.addRow("Provider", self.provider)
        fields.addRow("API key", self.key)
        fields.addRow("Model", line)
        fields.addRow("Question", self.question)
        self.send = QPushButton("Send question and visible text")
        fields.addRow(self.send)
        layout.addWidget(self.form)
        self.form.hide()
        self.answer = QPlainTextEdit()
        self.answer.setReadOnly(True)
        self.answer.hide()
        layout.addWidget(self.answer, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.connect_button.clicked.connect(self.show_provider)
        self.provider.currentTextChanged.connect(self.load_account)
        self.models.clicked.connect(lambda: self.call(False))
        self.send.clicked.connect(lambda: self.call(True))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.load_account()
        self.start("preview", excerpt, copy, filename[filename.rfind("."):].lower())

    def show_provider(self):
        self.form.show()
        self.connect_button.hide()
        self.status.setText("Only the displayed excerpt and question will be sent when you choose Send.")

    def load_account(self):
        key, model = self.accounts.get(self.provider.currentText(), ("", ""))
        self.key.setText(key)
        self.model.clear()
        self.model.setEditText(model)

    def start(self, kind, func, *args):
        self.kind = kind
        self.future = self.pool.submit(func, *args)
        self.form.setEnabled(False)
        self.connect_button.setEnabled(False)
        self.status.setText("Reading saved copy…" if kind == "preview" else "Contacting provider…")
        self.timer.start(100)

    def call(self, send):
        provider, key, model = self.provider.currentText(), self.key.text().strip(), self.model.currentText().strip()
        if not key or (send and not all([model, self.question.text().strip(), self.content.toPlainText().strip()])):
            self.status.setText("Enter an API key. To send, include a model, question and text.")
            return
        self.accounts[provider] = (key, model)
        prompt = self.question.text() + "\n\nDocument excerpt:\n" + self.content.toPlainText()
        self.start("answer" if send else "models", api, provider, key, model, prompt if send else None)

    def poll(self):
        if not self.future.done():
            return
        self.timer.stop()
        self.form.setEnabled(True)
        self.connect_button.setEnabled(True)
        try:
            result = self.future.result()
            self.status.clear()
            if self.kind == "preview":
                self.content.setPlainText(result)
            elif self.kind == "models":
                self.model.clear()
                self.model.addItems(result)
                self.status.setText("Choose a text model available to your account.")
            else:
                self.answer.setPlainText(result)
                self.answer.show()
        except Exception as exc:
            self.status.setText(str(exc))

    def done(self, result):
        self.timer.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
        super().done(result)
