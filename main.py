import sys

from PySide6.QtWidgets import QApplication, QDialog

from ag_iptv.core import APP_NAME, APP_ORG, configure_account, log
from ag_iptv.ui.login import LoginDialog


def main():
    log("========== APP START ==========")
    app = QApplication(sys.argv)
    app.setOrganizationName(APP_ORG)
    app.setApplicationName(APP_NAME)

    login = LoginDialog()
    if login.exec() != QDialog.Accepted or not login.accepted_config:
        return 0

    configure_account(*login.accepted_config)

    # Import after configure_account so UI modules see account-specific cache paths.
    from ag_iptv.ui.main_window import MainWindow

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
