from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout

from ag_iptv.core import APP_NAME, APP_ORG, validate_account

# ---------- LOGIN ----------

class LoginDialog(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AG IPTV - Login")
        self.setMinimumWidth(430)
        self.settings = QSettings(APP_ORG, APP_NAME)
        self.accepted_config = None
        self._build_ui()
        self._load_saved_login()

    def _build_ui(self):
        self.setStyleSheet("""
        QDialog {
            background-color: #030712;
            color: #f4f8ff;
            font-family: Segoe UI;
        }
        QLabel#LoginTitle {
            font-size: 22px;
            font-weight: bold;
            color: #f4f8ff;
        }
        QLabel#LoginHelp {
            color: #9db9df;
        }
        QLineEdit {
            background-color: #071a33;
            border-radius: 8px;
            border: 1px solid #1b4f8f;
            padding: 8px 10px;
            color: #f4f8ff;
        }
        QLineEdit:focus {
            border: 1px solid #73b7ff;
        }
        QPushButton {
            background-color: #0b2348;
            border-radius: 8px;
            padding: 8px 14px;
            color: #f4f8ff;
            border: 1px solid #1b4f8f;
        }
        QPushButton:hover {
            background-color: #0f3d8c;
            border-color: #73b7ff;
        }
        QCheckBox {
            color: #b8c7dc;
        }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        title = QLabel("AG IPTV")
        title.setObjectName("LoginTitle")
        layout.addWidget(title)

        help_text = QLabel("Enter your IPTV provider details. Saved logins are stored for this Windows user.")
        help_text.setObjectName("LoginHelp")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        self.server_edit = QLineEdit()
        self.server_edit.setPlaceholderText("Server URL, e.g. http://example.com")
        layout.addWidget(self.server_edit)

        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("Username")
        layout.addWidget(self.username_edit)

        self.password_edit = QLineEdit()
        self.password_edit.setPlaceholderText("Password")
        self.password_edit.setEchoMode(QLineEdit.Password)
        layout.addWidget(self.password_edit)

        self.remember_check = QCheckBox("Remember login on this computer")
        self.remember_check.setChecked(True)
        layout.addWidget(self.remember_check)

        buttons = QHBoxLayout()
        buttons.addStretch()

        self.login_btn = QPushButton("Login")
        self.login_btn.clicked.connect(self.try_login)
        buttons.addWidget(self.login_btn)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)

    def _load_saved_login(self):
        self.server_edit.setText(self.settings.value("login/base_url", ""))
        self.username_edit.setText(self.settings.value("login/username", ""))
        self.password_edit.setText(self.settings.value("login/password", ""))
        self.remember_check.setChecked(self.settings.value("login/remember", "true") == "true")

    def _save_login(self, base_url: str, username: str, password: str):
        if self.remember_check.isChecked():
            self.settings.setValue("login/base_url", base_url)
            self.settings.setValue("login/username", username)
            self.settings.setValue("login/password", password)
            self.settings.setValue("login/remember", "true")
        else:
            self.settings.remove("login")
            self.settings.setValue("login/remember", "false")

    def try_login(self):
        base_url = self.server_edit.text().strip()
        username = self.username_edit.text().strip()
        password = self.password_edit.text()

        if not base_url or not username or not password:
            QMessageBox.warning(self, "Missing details", "Enter server URL, username, and password.")
            return

        self.login_btn.setEnabled(False)
        self.login_btn.setText("Checking...")
        QApplication.processEvents()

        ok, message = validate_account(base_url, username, password)

        self.login_btn.setEnabled(True)
        self.login_btn.setText("Login")

        if not ok:
            QMessageBox.warning(self, "Login failed", message)
            return

        self._save_login(base_url, username, password)
        self.accepted_config = (base_url, username, password)
        self.accept()

