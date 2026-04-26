import os

from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QToolTip, QVBoxLayout, QWidget

# ---------- FULLSCREEN VIDEO WINDOW ----------

class FullscreenVideoWindow(QWidget):
    def __init__(self, parent_app):
        super().__init__()
        self.parent_app = parent_app
        self.setWindowTitle("Fullscreen Player")
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        self.setMouseTracking(True)
        self.setStyleSheet("background-color: black;")

        self.hide_timer = QTimer(self)
        self.hide_timer.timeout.connect(self.hide_controls)

        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self.update_progress)
        self.update_timer.timeout.connect(self.update_next_episode_prompt)
        self.update_timer.start(500)

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.video_frame = QFrame()
        self.video_frame.setStyleSheet("background-color: black;")
        self.video_frame.setMouseTracking(True)
        self.video_frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.main_layout.addWidget(self.video_frame)

        self.progress_preview = QFrame(self)
        self.progress_preview.setObjectName("FullscreenPreview")
        self.progress_preview.setFixedSize(200, 126)
        self.progress_preview.setAttribute(Qt.WA_StyledBackground, True)
        preview_layout = QVBoxLayout(self.progress_preview)
        preview_layout.setContentsMargins(6, 6, 6, 6)
        preview_layout.setSpacing(4)
        self.preview_image = QLabel()
        self.preview_image.setAlignment(Qt.AlignCenter)
        self.preview_image.setFixedHeight(84)
        preview_layout.addWidget(self.preview_image)
        self.preview_time = QLabel("00:00")
        self.preview_time.setAlignment(Qt.AlignCenter)
        preview_layout.addWidget(self.preview_time)
        self.progress_preview.hide()

        self.next_episode_prompt = QFrame(self)
        self.next_episode_prompt.setObjectName("FullscreenNextPrompt")
        self.next_episode_prompt.setFixedSize(360, 96)
        self.next_episode_prompt.setAttribute(Qt.WA_StyledBackground, True)
        next_layout = QVBoxLayout(self.next_episode_prompt)
        next_layout.setContentsMargins(12, 10, 12, 10)
        next_layout.setSpacing(6)
        self.next_episode_label = QLabel("")
        self.next_episode_label.setWordWrap(True)
        next_layout.addWidget(self.next_episode_label)
        self.next_episode_prompt_btn = QPushButton("Play Next Episode")
        self.next_episode_prompt_btn.clicked.connect(self.parent_app.play_next_episode)
        next_layout.addWidget(self.next_episode_prompt_btn)
        self.next_episode_prompt.hide()

        self.controls = QFrame(self)
        self.controls.setObjectName("FullscreenControls")
        self.controls.setFixedHeight(92)
        self.controls.setMouseTracking(True)
        self.controls.setStyleSheet("""
            QFrame#FullscreenControls {
                background-color: rgba(0, 0, 0, 185);
            }
            QPushButton {
                background: transparent;
                border: none;
                color: white;
                font-size: 20px;
                padding: 6px 10px;
            }
            QPushButton:hover {
                color: #38bdf8;
            }
            QLabel {
                color: white;
                font-size: 12px;
            }
            QFrame#FullscreenPreview {
                background-color: rgba(0, 0, 0, 220);
                border: 1px solid #73b7ff;
                border-radius: 8px;
            }
            QFrame#FullscreenNextPrompt {
                background-color: rgba(0, 0, 0, 225);
                border: 1px solid #73b7ff;
                border-radius: 10px;
            }
            QSlider::groove:horizontal {
                height: 5px;
                background: #555;
                border-radius: 2px;
            }
            QSlider::handle:horizontal {
                background: white;
                width: 12px;
                margin: -4px 0;
                border-radius: 6px;
            }
        """)

        controls_layout = QVBoxLayout(self.controls)
        controls_layout.setContentsMargins(24, 8, 24, 12)
        controls_layout.setSpacing(4)

        self.progress = QSlider(Qt.Horizontal)
        self.progress.setMouseTracking(True)
        self.progress.setMinimum(0)
        self.progress.setMaximum(1000)
        self.progress.sliderReleased.connect(self.seek_to_slider)
        self.progress.mouseMoveEvent = self.progress_mouse_move
        self.progress.mousePressEvent = self.progress_mouse_press
        self.progress.leaveEvent = self.progress_mouse_leave
        controls_layout.addWidget(self.progress)

        bottom_row = QHBoxLayout()

        self.play_btn = QPushButton("⏸")
        self.play_btn.clicked.connect(self.parent_app.toggle_pause)
        bottom_row.addWidget(self.play_btn)

        self.time_label = QLabel("00:00 / 00:00")
        bottom_row.addWidget(self.time_label)

        bottom_row.addStretch()

        self.vol_btn = QPushButton("🔊")
        self.vol_btn.clicked.connect(self.parent_app.toggle_mute)
        bottom_row.addWidget(self.vol_btn)

        self.sub_btn = QPushButton("CC")
        self.sub_btn.clicked.connect(self.parent_app.toggle_subtitles)
        bottom_row.addWidget(self.sub_btn)

        self.next_btn = QPushButton("Next")
        self.next_btn.clicked.connect(self.parent_app.play_next_episode)
        self.next_btn.hide()
        bottom_row.addWidget(self.next_btn)

        self.exit_btn = QPushButton("⛶")
        self.exit_btn.clicked.connect(self.parent_app.exit_video_fullscreen)
        bottom_row.addWidget(self.exit_btn)

        controls_layout.addLayout(bottom_row)

        self.controls.raise_()
        self.show_controls()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.controls.setGeometry(
            0,
            self.height() - self.controls.height(),
            self.width(),
            self.controls.height()
        )
        if hasattr(self, "progress_preview") and self.progress_preview.isVisible():
            self.progress_preview.raise_()
        if hasattr(self, "next_episode_prompt"):
            self.position_next_episode_prompt()

    def mouseMoveEvent(self, event):
        self.show_controls()
        super().mouseMoveEvent(event)

    def show_controls(self):
        self.controls.show()
        self.setCursor(Qt.ArrowCursor)
        self.hide_timer.start(3000)

    def hide_controls(self):
        self.controls.hide()
        self.setCursor(Qt.BlankCursor)

    def position_next_episode_prompt(self):
        x = max(12, self.width() - self.next_episode_prompt.width() - 24)
        y = max(12, self.height() - self.controls.height() - self.next_episode_prompt.height() - 24)
        self.next_episode_prompt.move(x, y)
        if self.next_episode_prompt.isVisible():
            self.next_episode_prompt.raise_()

    def update_next_episode_prompt(self):
        try:
            pos = self.parent_app.player.time_pos or 0
            dur = self.parent_app.player.duration or 0
            has_next = getattr(self.parent_app, "next_episode_item", None) is not None
            self.next_btn.setVisible(has_next)
            should_show = has_next and not self.parent_app.is_live_playback() and dur > 0 and (dur - pos) <= 90
            if should_show:
                next_item = self.parent_app.next_episode_item
                self.next_episode_label.setText(f"Up next: {next_item.episode_label or next_item.name}")
                self.position_next_episode_prompt()
                self.next_episode_prompt.show()
                self.next_episode_prompt.raise_()
            else:
                self.next_episode_prompt.hide()
        except Exception:
            pass

    def update_progress(self):
        try:
            pos = self.parent_app.player.time_pos or 0
            dur = self.parent_app.player.duration or 0

            if self.parent_app.is_live_playback():
                self.progress.blockSignals(True)
                self.progress.setValue(0)
                self.progress.setEnabled(False)
                self.progress.blockSignals(False)
                self.time_label.setText("Live")
            elif dur > 0:
                self.progress.setEnabled(True)
                self.progress.blockSignals(True)
                self.progress.setValue(int((pos / dur) * 1000))
                self.progress.blockSignals(False)
                self.time_label.setText(f"{self.format_time(pos)} / {self.format_time(dur)}")
            else:
                self.progress.setEnabled(True)
                self.time_label.setText(f"{self.format_time(pos)} / 00:00")
            self.play_btn.setText("▶" if self.parent_app.is_paused else "⏸")
            self.vol_btn.setText("🔇" if getattr(self.parent_app, "is_muted", False) else "🔊")

        except Exception:
            pass

    def seek_to_slider(self):
        if self.parent_app.is_live_playback():
            return
        try:
            dur = self.parent_app.player.duration or 0
            if dur > 0:
                target = (self.progress.value() / 1000) * dur
                self.parent_app.player.time_pos = target
        except Exception:
            pass

    def progress_mouse_press(self, event):
        if self.parent_app.is_live_playback():
            return
        self.seek_from_mouse(event)
        QSlider.mousePressEvent(self.progress, event)

    def progress_mouse_move(self, event):
        try:
            if self.parent_app.is_live_playback():
                QToolTip.showText(event.globalPosition().toPoint(), "Live stream")
                return

            dur = self.parent_app.player.duration or 0
            if dur <= 0:
                QToolTip.showText(event.globalPosition().toPoint(), "Live stream")
                return

            ratio = max(0, min(1, event.position().x() / self.progress.width()))
            preview_time = ratio * dur

            self.show_progress_preview(event, preview_time)

        except Exception:
            pass

        QSlider.mouseMoveEvent(self.progress, event)

    def progress_mouse_leave(self, event):
        QToolTip.hideText()
        if hasattr(self, "progress_preview"):
            self.progress_preview.hide()
        QSlider.leaveEvent(self.progress, event)

    def show_progress_preview(self, event, preview_time):
        self.preview_time.setText(self.format_time(preview_time))
        thumb_path = self.parent_app.get_or_request_thumbnail(preview_time)
        art_path = thumb_path or getattr(self.parent_app, "current_art_path", "")

        if art_path and os.path.exists(art_path):
            pixmap = QPixmap(art_path)
            if not pixmap.isNull():
                self.preview_image.setPixmap(pixmap.scaled(
                    self.preview_image.size(),
                    Qt.KeepAspectRatioByExpanding,
                    Qt.SmoothTransformation
                ))
            else:
                self.preview_image.setText("Generating...")
        else:
            self.preview_image.setText("Generating...")

        local_x = self.progress.mapTo(self, QPoint(int(event.position().x()), 0)).x()
        x = max(12, min(self.width() - self.progress_preview.width() - 12, local_x - self.progress_preview.width() // 2))
        y = max(12, self.height() - self.controls.height() - self.progress_preview.height() - 12)
        self.progress_preview.move(x, y)
        self.progress_preview.show()
        self.progress_preview.raise_()
        self.controls.raise_()

    def seek_from_mouse(self, event):
        if self.parent_app.is_live_playback():
            return
        try:
            dur = self.parent_app.player.duration or 0
            if dur <= 0:
                return

            ratio = max(0, min(1, event.position().x() / self.progress.width()))
            target = ratio * dur
            self.parent_app.player.time_pos = target

        except Exception:
            pass

    @staticmethod
    def format_time(seconds):
        try:
            seconds = int(seconds)
            h = seconds // 3600
            m = (seconds % 3600) // 60
            s = seconds % 60

            if h:
                return f"{h}:{m:02d}:{s:02d}"
            return f"{m:02d}:{s:02d}"
        except Exception:
            return "00:00"

    def keyPressEvent(self, event):
        self.show_controls()

        if event.key() in (Qt.Key_Escape, Qt.Key_F):
            self.parent_app.exit_video_fullscreen()
        elif event.key() == Qt.Key_Space:
            self.parent_app.toggle_pause()
        elif event.key() == Qt.Key_Left:
            self.parent_app.seek_relative(-10)
        elif event.key() == Qt.Key_Right:
            self.parent_app.seek_relative(10)
        elif event.key() == Qt.Key_S:
            self.parent_app.toggle_subtitles()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.parent_app.exit_video_fullscreen()
        event.accept()
