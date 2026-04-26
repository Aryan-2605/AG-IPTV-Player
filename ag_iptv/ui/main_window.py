import os
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional

import requests
from PySide6.QtCore import QByteArray, QEvent, QModelIndex, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QListView, QMenu, QPushButton, QSizePolicy,
    QDialog, QSlider, QSplitter, QVBoxLayout, QWidget,
)

import ag_iptv.core as core
from ag_iptv.core import (
    MAX_EPG_FETCH, MAX_IMAGE_FETCH, MPV_OPTS, POSTER_PIXMAPS, MediaItem,
    SubtitleTrack, cached_image_for_url, category_sort_key, choose_episode_stream,
    choose_working_stream,
    decode_epg_text, generate_video_thumbnail, get_epg_for_stream,
    get_account_info, get_live_categories, get_live_streams, get_series, get_series_categories,
    get_series_info, get_vod_categories, get_vod_streams, image_cache_path, load_items_cache,
    load_json_state, log, save_items_cache, save_json_state, signals,
    thumbnail_bucket, thumbnail_cache_path,
)
from ag_iptv.ui.fullscreen import FullscreenVideoWindow
from ag_iptv.ui.media_list import MediaItemDelegate, MediaListModel

import mpv

# ---------- MAIN WINDOW ----------

class SeriesEpisodesDialog(QDialog):
    def __init__(self, parent_app, series_item: MediaItem, seasons):
        super().__init__(parent_app)
        self.parent_app = parent_app
        self.series_item = series_item
        self.seasons = seasons
        self.setWindowTitle(series_item.name)
        self.resize(820, 560)
        self.setStyleSheet(parent_app.styleSheet())
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        title = QLabel(self.series_item.name)
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        hero = QHBoxLayout()
        hero.setSpacing(14)
        poster = QLabel()
        poster.setFixedSize(150, 86)
        poster.setObjectName("PreviewImage")
        poster.setAlignment(Qt.AlignCenter)
        if self.series_item.image_path and os.path.exists(self.series_item.image_path):
            pixmap = QPixmap(self.series_item.image_path)
            if not pixmap.isNull():
                poster.setPixmap(pixmap.scaled(poster.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
        if not poster.pixmap():
            poster.setText("Series")
        hero.addWidget(poster)

        hero_text = QVBoxLayout()
        self.resume_label = QLabel(self.parent_app.series_resume_text(self.series_item.uid))
        self.resume_label.setObjectName("Subtitle")
        self.resume_label.setWordWrap(True)
        hero_text.addWidget(self.resume_label)

        self.season_combo = QComboBox()
        self.season_combo.currentIndexChanged.connect(self.on_season_changed)
        hero_text.addWidget(self.season_combo)
        hero_text.addStretch()
        hero.addLayout(hero_text, stretch=1)
        layout.addLayout(hero)

        self.episode_list = QListWidget()
        self.episode_list.setObjectName("CategoryRail")
        self.episode_list.itemDoubleClicked.connect(self.play_selected)
        layout.addWidget(self.episode_list, stretch=1)

        buttons = QHBoxLayout()
        buttons.addStretch()
        play_btn = QPushButton("Play Episode")
        play_btn.clicked.connect(self.play_selected)
        buttons.addWidget(play_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.reject)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

        for season_name in self.seasons:
            self.season_combo.addItem(season_name, season_name)
        if self.season_combo.count():
            self.on_season_changed(0)

    def on_season_changed(self, index):
        self.episode_list.clear()
        season_name = self.season_combo.currentData()
        if not season_name:
            return

        for idx, (episode, raw_episode) in enumerate(self.seasons.get(season_name, [])):
            resume = self.parent_app.watch_progress.get(episode.uid, {})
            suffix = ""
            if resume:
                suffix = f"  •  Resume {self.parent_app.format_time(resume.get('position') or 0)}"
            next_marker = "  •  Up Next" if episode.uid == self.parent_app.next_episode_uid_for_series(self.series_item.uid) else ""
            row = QListWidgetItem(f"{episode.episode_label or episode.name}{suffix}{next_marker}")
            row.setData(Qt.UserRole, (episode, raw_episode, idx))
            self.episode_list.addItem(row)
        if self.episode_list.count():
            self.episode_list.setCurrentRow(0)

    def play_selected(self):
        row = self.episode_list.currentItem()
        if not row:
            return
        episode, raw_episode, index = row.data(Qt.UserRole)
        playlist = self.seasons.get(self.season_combo.currentData(), [])
        self.parent_app.play_episode(self.series_item, episode, raw_episode, playlist, index)
        self.accept()


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AG IPTV - Live TV, Movies & Series")
        self.resize(1320, 760)
        self._apply_dark_palette()

        self.items: List[MediaItem] = []
        self.items_by_type: Dict[str, List[MediaItem]] = {"live": [], "movie": [], "series": []}
        self.filtered_items: List[MediaItem] = []
        self.loaded_sections = set()
        self.loading_sections = set()
        self.item_by_uid: Dict[str, MediaItem] = {}
        self.epg_requested = set()
        self.image_requested = set()
        self.thumbnail_requested = set()
        self.syncing_category_controls = False
        favourite_state = load_json_state("live_favourites", [])
        progress_state = load_json_state("watch_progress", {})
        ui_state = load_json_state("ui_state", {})
        self.favourite_live_uids = set(favourite_state if isinstance(favourite_state, list) else [])
        self.watch_progress = progress_state if isinstance(progress_state, dict) else {}
        self.ui_state = ui_state if isinstance(ui_state, dict) else {}
        self.watch_progress_suppressed = set()

        self.current_url: Optional[str] = None
        self.current_uid: str = ""
        self.current_name: str = ""
        self.current_art_path: str = ""
        self.current_media_type: str = ""
        self.current_resume_target: float = 0
        self.current_stream_id: int = 0
        self.current_container_extension: str = ""
        self.current_parent_uid: str = ""
        self.current_season_label: str = ""
        self.current_episode_label: str = ""
        self.current_series_item: Optional[MediaItem] = None
        self.current_episode_playlist = []
        self.current_episode_index: int = -1
        self.next_episode_item: Optional[MediaItem] = None
        self.next_episode_raw = None
        self.live_last_pos: float = 0
        self.live_last_progress_at: float = 0
        self.live_reconnect_in_progress = False
        self.player_overlay_hovered = False
        self.is_paused = False
        self.is_muted = False
        self.last_volume = 80
        self.fullscreen_window: Optional[FullscreenVideoWindow] = None
        self.is_video_fullscreen = False
        self.syncing_subtitle_combo = False
        self.subtitle_tracks = []
        self.last_updated = {"live": None, "movie": None, "series": None}
        self.section_from_cache = {"live": False, "movie": False, "series": False}

        log("[MPV] Creating player")
        self.player = mpv.MPV(**MPV_OPTS)

        self._build_ui()
        self.ui_state_timer = QTimer(self)
        self.ui_state_timer.setSingleShot(True)
        self.ui_state_timer.timeout.connect(self.save_ui_state)
        self.restore_ui_state()
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self.apply_filters)
        self.subtitle_timer = QTimer(self)
        self.subtitle_timer.timeout.connect(self.refresh_subtitle_tracks)
        self.subtitle_timer.start(1200)
        self.main_progress_timer = QTimer(self)
        self.main_progress_timer.timeout.connect(self.update_main_progress)
        self.main_progress_timer.start(500)
        self.watch_progress_timer = QTimer(self)
        self.watch_progress_timer.timeout.connect(self.save_current_watch_progress)
        self.watch_progress_timer.start(10000)
        self.live_watchdog_timer = QTimer(self)
        self.live_watchdog_timer.timeout.connect(self.watch_live_stream)
        self.live_watchdog_timer.start(2500)
        self.player_overlay_hide_timer = QTimer(self)
        self.player_overlay_hide_timer.setSingleShot(True)
        self.player_overlay_hide_timer.timeout.connect(self.hide_player_overlay)

        signals.data_loaded.connect(self.on_data_loaded)
        signals.epg_loaded.connect(self.on_epg_loaded)
        signals.image_loaded.connect(self.on_image_loaded)
        signals.thumbnail_loaded.connect(self.on_thumbnail_loaded)
        signals.status.connect(self.set_status)

        self._ensure_section_loaded("live")
        QTimer.singleShot(0, self.fetch_account_expiry)

    def _build_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        title = QLabel("AG IPTV")
        title.setObjectName("AppTitle")
        top_bar.addWidget(title)

        subtitle = QLabel(" • Live TV + Movies + Series")
        subtitle.setObjectName("Subtitle")
        top_bar.addWidget(subtitle)
        top_bar.addStretch()

        section_label = QLabel("Section")
        section_label.setObjectName("ControlLabel")
        top_bar.addWidget(section_label)

        self.type_combo = QComboBox()
        self.type_combo.addItem("Live TV", "live")
        self.type_combo.addItem("Movies", "movie")
        self.type_combo.addItem("Series", "series")
        self.type_combo.currentIndexChanged.connect(self.on_type_changed)
        top_bar.addWidget(self.type_combo)

        search_label = QLabel("Search")
        search_label.setObjectName("ControlLabel")
        top_bar.addWidget(search_label)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Type to filter...")
        self.search_edit.setMinimumWidth(320)
        self.search_edit.setMaximumWidth(720)
        self.search_edit.textChanged.connect(self.schedule_filter)
        self.search_edit.returnPressed.connect(self.apply_filters)
        top_bar.addWidget(self.search_edit, stretch=1)

        apply_btn = QPushButton("Apply")
        apply_btn.clicked.connect(self.apply_filters)
        top_bar.addWidget(apply_btn)

        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self.clear_filters)
        top_bar.addWidget(clear_btn)

        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self.refresh_current_section)
        top_bar.addWidget(self.refresh_btn)

        category_label = QLabel("Category")
        category_label.setObjectName("ControlLabel")
        top_bar.addWidget(category_label)

        self.category_combo = QComboBox()
        self.category_combo.setMinimumWidth(230)
        self.category_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.category_combo.setMinimumContentsLength(22)
        self.category_combo.addItem("All", None)
        self.category_combo.currentIndexChanged.connect(self.on_category_combo_changed)
        top_bar.addWidget(self.category_combo)

        main_layout.addLayout(top_bar)

        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.splitterMoved.connect(self.schedule_ui_state_save)
        main_layout.addWidget(self.main_splitter, stretch=1)

        left_widget = QWidget()
        left_widget.setObjectName("LeftPanel")
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(8)

        guide_title = QLabel("Browse")
        guide_title.setObjectName("SectionTitle")
        left_layout.addWidget(guide_title)

        browse_layout = QHBoxLayout()
        browse_layout.setContentsMargins(0, 0, 0, 0)
        browse_layout.setSpacing(10)

        self.category_list = QListWidget()
        self.category_list.setObjectName("CategoryRail")
        self.category_list.setFixedWidth(210)
        self.category_list.addItem(self._make_category_item("All", None))
        self.category_list.setCurrentRow(0)
        self.category_list.currentItemChanged.connect(self.on_category_list_changed)
        browse_layout.addWidget(self.category_list)

        self.list_model = MediaListModel()
        self.media_list = QListView()
        self.media_list.setObjectName("MediaList")
        self.media_list.setModel(self.list_model)
        self.media_list.setItemDelegate(MediaItemDelegate(self.media_list))
        self.media_list.setUniformItemSizes(True)
        self.media_list.setMouseTracking(True)
        self.media_list.setSelectionMode(QListView.SingleSelection)
        self.media_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.media_list.customContextMenuRequested.connect(self.show_media_context_menu)
        self.media_list.clicked.connect(self.play_index)
        self.media_list.activated.connect(self.play_index)
        self.media_list.verticalScrollBar().valueChanged.connect(self.schedule_visible_epg_fetch)
        self.media_list.verticalScrollBar().valueChanged.connect(self.schedule_visible_image_fetch)

        browse_layout.addWidget(self.media_list, stretch=1)
        left_layout.addLayout(browse_layout, stretch=1)
        self.main_splitter.addWidget(left_widget)

        right_widget = QWidget()
        right_widget.setObjectName("RightPanel")
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(10, 10, 10, 10)
        right_layout.setSpacing(8)

        video_label = QLabel("Player")
        video_label.setObjectName("SectionTitle")
        right_layout.addWidget(video_label)

        self.video_frame = QFrame()
        self.video_frame.setObjectName("VideoFrame")
        self.video_frame.setMinimumSize(720, 420)
        self.video_frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.video_frame.setMouseTracking(True)
        self.video_frame.installEventFilter(self)
        right_layout.addWidget(self.video_frame)

        self.video_surface = QFrame(self.video_frame)
        self.video_surface.setObjectName("VideoSurface")
        self.video_surface.setStyleSheet("background-color: black;")
        self.video_surface.setMouseTracking(True)
        self.video_surface.installEventFilter(self)

        self.player_overlay = QFrame(self.video_frame)
        self.player_overlay.setObjectName("PlayerOverlay")
        self.player_overlay.setFixedHeight(104)
        self.player_overlay.setMouseTracking(True)
        self.player_overlay.installEventFilter(self)
        self.player_overlay.setAttribute(Qt.WA_StyledBackground, True)

        overlay_layout = QVBoxLayout(self.player_overlay)
        overlay_layout.setContentsMargins(18, 8, 18, 12)
        overlay_layout.setSpacing(8)

        self.main_progress = QSlider(Qt.Horizontal)
        self.main_progress.setObjectName("MainProgress")
        self.main_progress.setMouseTracking(True)
        self.main_progress.setMinimum(0)
        self.main_progress.setMaximum(1000)
        self.main_progress.sliderReleased.connect(self.seek_to_main_slider)
        self.main_progress.mousePressEvent = self.main_progress_mouse_press
        self.main_progress.mouseMoveEvent = self.main_progress_mouse_move
        self.main_progress.leaveEvent = self.main_progress_mouse_leave
        overlay_layout.addWidget(self.main_progress)

        # Playback controls
        controls = QHBoxLayout()
        controls.setSpacing(10)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("OverlayButton")
        self.pause_btn.clicked.connect(self.toggle_pause)
        controls.addWidget(self.pause_btn)

        stop_btn = QPushButton("Stop")
        stop_btn.setObjectName("OverlayButton")
        stop_btn.clicked.connect(self.stop_playback)
        controls.addWidget(stop_btn)

        back_btn = QPushButton("⏪ -10s")
        back_btn.setObjectName("OverlayButton")
        back_btn.clicked.connect(lambda: self.seek_relative(-10))
        controls.addWidget(back_btn)

        forward_btn = QPushButton("+30s ⏩")
        forward_btn.setObjectName("OverlayButton")
        forward_btn.clicked.connect(lambda: self.seek_relative(30))
        controls.addWidget(forward_btn)

        fullscreen_btn = QPushButton("Fullscreen")
        fullscreen_btn.setObjectName("OverlayButton")
        fullscreen_btn.clicked.connect(self.enter_video_fullscreen)
        controls.addWidget(fullscreen_btn)

        self.next_episode_btn = QPushButton("Next Episode")
        self.next_episode_btn.setObjectName("OverlayButton")
        self.next_episode_btn.clicked.connect(self.play_next_episode)
        self.next_episode_btn.hide()
        controls.addWidget(self.next_episode_btn)

        self.main_time_label = QLabel("00:00 / 00:00")
        self.main_time_label.setObjectName("OverlayLabel")
        controls.addWidget(self.main_time_label)

        controls.addStretch()

        controls.addWidget(QLabel("Subtitles"))

        self.subtitle_combo = QComboBox()
        self.subtitle_combo.setFixedWidth(190)
        self.subtitle_combo.addItem("Off", None)
        self.subtitle_combo.currentIndexChanged.connect(self.on_subtitle_selected)
        controls.addWidget(self.subtitle_combo)

        controls.addWidget(QLabel("Volume"))

        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setMinimum(0)
        self.volume_slider.setMaximum(100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(140)
        self.volume_slider.valueChanged.connect(self.set_volume)
        controls.addWidget(self.volume_slider)

        overlay_layout.addLayout(controls)
        for child in self.player_overlay.findChildren(QWidget):
            child.setMouseTracking(True)
            child.installEventFilter(self)
        self.player_overlay.raise_()

        self.progress_preview = QFrame(self.video_frame)
        self.progress_preview.setObjectName("ProgressPreview")
        self.progress_preview.setFixedSize(180, 118)
        self.progress_preview.setAttribute(Qt.WA_StyledBackground, True)
        preview_layout = QVBoxLayout(self.progress_preview)
        preview_layout.setContentsMargins(6, 6, 6, 6)
        preview_layout.setSpacing(4)
        self.preview_image = QLabel()
        self.preview_image.setObjectName("PreviewImage")
        self.preview_image.setAlignment(Qt.AlignCenter)
        self.preview_image.setFixedHeight(78)
        preview_layout.addWidget(self.preview_image)
        self.preview_time = QLabel("00:00")
        self.preview_time.setObjectName("PreviewTime")
        self.preview_time.setAlignment(Qt.AlignCenter)
        preview_layout.addWidget(self.preview_time)
        self.progress_preview.hide()

        self.next_episode_prompt = QFrame(self.video_frame)
        self.next_episode_prompt.setObjectName("NextEpisodePrompt")
        self.next_episode_prompt.setFixedSize(340, 92)
        self.next_episode_prompt.setAttribute(Qt.WA_StyledBackground, True)
        next_layout = QVBoxLayout(self.next_episode_prompt)
        next_layout.setContentsMargins(12, 10, 12, 10)
        next_layout.setSpacing(6)
        self.next_episode_prompt_label = QLabel("")
        self.next_episode_prompt_label.setObjectName("NextEpisodeLabel")
        self.next_episode_prompt_label.setWordWrap(True)
        next_layout.addWidget(self.next_episode_prompt_label)
        next_btn = QPushButton("Play Next Episode")
        next_btn.setObjectName("OverlayButton")
        next_btn.clicked.connect(self.play_next_episode)
        next_layout.addWidget(next_btn)
        self.next_episode_prompt.hide()

        info = QLabel(
            "Lists are virtualized, cached, and loaded by section. "
            "Fullscreen shortcuts: Esc/F exit, Space pause, Left/Right seek."
        )
        info.setObjectName("Subtitle")
        right_layout.addWidget(info)

        self.main_splitter.addWidget(right_widget)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)

        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(0, 0, 0, 0)
        bottom_bar.setSpacing(10)

        self.status_label = QLabel("Ready.")
        self.status_label.setObjectName("StatusLabel")
        bottom_bar.addWidget(self.status_label, stretch=1)

        self.subscription_label = QLabel("")
        self.subscription_label.setObjectName("SubscriptionLabel")
        self.subscription_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bottom_bar.addWidget(self.subscription_label)

        main_layout.addLayout(bottom_bar)

    def _apply_dark_palette(self):
        pal = QPalette()
        pal.setColor(QPalette.Window, QColor("#030712"))
        pal.setColor(QPalette.Base, QColor("#07111f"))
        pal.setColor(QPalette.Text, QColor("#f4f8ff"))
        pal.setColor(QPalette.ButtonText, QColor("#f4f8ff"))
        pal.setColor(QPalette.Button, QColor("#0b2348"))
        pal.setColor(QPalette.WindowText, QColor("#f4f8ff"))
        self.setPalette(pal)
        self.setAutoFillBackground(True)

        self.setStyleSheet("""
        QWidget {
            background-color: #030712;
            color: #f4f8ff;
            font-family: Segoe UI;
        }
        QWidget#LeftPanel, QWidget#RightPanel {
            background-color: #061226;
            border: 1px solid #0f2d57;
            border-radius: 12px;
        }
        QLabel#AppTitle {
            font-size: 22px;
            font-weight: bold;
            color: #f4f8ff;
        }
        QLabel#Subtitle {
            color: #b8c7dc;
        }
        QLabel#ControlLabel {
            color: #9db9df;
            font-size: 11px;
            font-weight: 600;
        }
        QLabel#SectionTitle {
            font-size: 15px;
            font-weight: 600;
            color: #f4f8ff;
        }
        QFrame#VideoFrame {
            background-color: #000000;
            border-radius: 12px;
            border: 1px solid #1d4f91;
        }
        QFrame#PlayerOverlay {
            background-color: rgba(0, 0, 0, 205);
            border-radius: 0px;
        }
        QFrame#PlayerOverlay QPushButton#OverlayButton {
            background-color: rgba(9, 18, 32, 165);
            border: 1px solid rgba(115, 183, 255, 95);
            border-radius: 16px;
            padding: 7px 14px;
            color: #ffffff;
        }
        QFrame#PlayerOverlay QPushButton#OverlayButton:hover {
            background-color: rgba(29, 96, 173, 210);
            border-color: #73b7ff;
        }
        QSlider#MainProgress::groove:horizontal {
            height: 5px;
            background: rgba(148, 163, 184, 125);
            border-radius: 2px;
        }
        QSlider#MainProgress::handle:horizontal {
            background: #ffffff;
            width: 13px;
            margin: -5px 0;
            border-radius: 6px;
        }
        QLabel#OverlayLabel {
            color: #ffffff;
            background: transparent;
        }
        QFrame#ProgressPreview {
            background-color: rgba(0, 0, 0, 220);
            border: 1px solid #73b7ff;
            border-radius: 8px;
        }
        QFrame#NextEpisodePrompt {
            background-color: rgba(0, 0, 0, 225);
            border: 1px solid #73b7ff;
            border-radius: 10px;
        }
        QLabel#NextEpisodeLabel {
            background: transparent;
            color: #ffffff;
            font-weight: 600;
        }
        QLabel#PreviewImage {
            background-color: #061226;
            border-radius: 6px;
            color: #b8c7dc;
        }
        QLabel#PreviewTime {
            background: transparent;
            color: #ffffff;
            font-weight: 600;
        }
        QLabel#StatusLabel {
            color: #9db9df;
            padding: 4px;
        }
        QLabel#SubscriptionLabel {
            color: #b8c7dc;
            padding: 4px 8px;
            font-weight: 600;
        }
        QLineEdit, QComboBox {
            background-color: #071a33;
            border-radius: 8px;
            border: 1px solid #1b4f8f;
            padding: 6px 8px;
            color: #f4f8ff;
        }
        QLineEdit:focus, QComboBox:focus {
            border: 1px solid #73b7ff;
        }
        QPushButton {
            background-color: #0b2348;
            border-radius: 8px;
            padding: 6px 12px;
            color: #f4f8ff;
            border: 1px solid #1b4f8f;
        }
        QPushButton:hover {
            background-color: #0f3d8c;
            border-color: #73b7ff;
        }
        QSlider::groove:horizontal {
            height: 6px;
            background: #15355f;
            border-radius: 3px;
        }
        QSlider::handle:horizontal {
            background: #73b7ff;
            width: 14px;
            margin: -4px 0;
            border-radius: 7px;
        }
        QListView#MediaList, QListWidget#CategoryRail {
            background-color: #030b17;
            border: 1px solid #102849;
            border-radius: 10px;
            outline: none;
        }
        QListView#MediaList::item {
            padding: 0px;
        }
        QListWidget#CategoryRail::item {
            min-height: 34px;
            padding: 7px 10px;
            margin: 2px 4px;
            border-radius: 8px;
            color: #b8c7dc;
        }
        QListWidget#CategoryRail::item:selected {
            background-color: #0f3d8c;
            color: #ffffff;
            border: 1px solid #73b7ff;
        }
        QListWidget#CategoryRail::item:hover {
            background-color: #102849;
            color: #ffffff;
        }
        QScrollBar:vertical {
            background: #061226;
            width: 10px;
            margin: 4px 2px 4px 2px;
            border-radius: 5px;
        }
        QScrollBar::handle:vertical {
            background: #1d62ad;
            min-height: 36px;
            border-radius: 5px;
        }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
            height: 0px;
        }
        """)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.position_player_overlay()
        self.schedule_ui_state_save()

    def closeEvent(self, event):
        self.save_current_watch_progress(force=True)
        self.save_ui_state()
        super().closeEvent(event)

    def schedule_ui_state_save(self):
        if hasattr(self, "ui_state_timer"):
            self.ui_state_timer.start(700)

    def save_ui_state(self):
        try:
            self.ui_state = {
                "geometry": bytes(self.saveGeometry()).hex(),
                "main_splitter": self.main_splitter.sizes() if hasattr(self, "main_splitter") else [],
            }
            save_json_state("ui_state", self.ui_state)
        except Exception as e:
            log(f"[UI STATE ERROR] save: {repr(e)}")

    def restore_ui_state(self):
        try:
            geometry = self.ui_state.get("geometry")
            if isinstance(geometry, str) and geometry:
                self.restoreGeometry(QByteArray.fromHex(geometry.encode("ascii")))

            sizes = self.ui_state.get("main_splitter")
            if isinstance(sizes, list) and len(sizes) == 2 and all(isinstance(v, int) and v > 0 for v in sizes):
                QTimer.singleShot(0, lambda: self.main_splitter.setSizes(sizes))
        except Exception as e:
            log(f"[UI STATE ERROR] restore: {repr(e)}")

    def eventFilter(self, obj, event):
        overlay = getattr(self, "player_overlay", None)
        is_player_child = overlay is not None and isinstance(obj, QWidget) and (obj == overlay or overlay.isAncestorOf(obj))
        if hasattr(self, "video_frame") and (
            obj in (self.video_frame, getattr(self, "video_surface", None), overlay) or is_player_child
        ):
            if event.type() in (QEvent.MouseMove, QEvent.Enter):
                self.show_player_overlay()
                self.player_overlay_hovered = is_player_child
            elif event.type() == QEvent.Leave and is_player_child:
                self.player_overlay_hovered = False
                self.schedule_player_overlay_hide()
            elif event.type() == QEvent.Resize:
                self.position_player_overlay()
        return super().eventFilter(obj, event)

    def position_player_overlay(self):
        if not hasattr(self, "player_overlay"):
            return

        if hasattr(self, "video_surface"):
            self.video_surface.setGeometry(0, 0, self.video_frame.width(), self.video_frame.height())

        self.player_overlay.setGeometry(
            0,
            max(0, self.video_frame.height() - self.player_overlay.height()),
            self.video_frame.width(),
            self.player_overlay.height()
        )
        if hasattr(self, "video_surface"):
            self.video_surface.lower()
        self.player_overlay.raise_()
        if hasattr(self, "next_episode_prompt"):
            self.position_next_episode_prompt()

    def position_next_episode_prompt(self):
        if not hasattr(self, "next_episode_prompt"):
            return
        x = max(12, self.video_frame.width() - self.next_episode_prompt.width() - 18)
        y = max(12, self.video_frame.height() - self.player_overlay.height() - self.next_episode_prompt.height() - 18)
        self.next_episode_prompt.move(x, y)
        if self.next_episode_prompt.isVisible():
            self.next_episode_prompt.raise_()

    def show_player_overlay(self):
        if not hasattr(self, "player_overlay"):
            return
        self.position_player_overlay()
        self.player_overlay.show()
        if hasattr(self, "player_overlay_hide_timer"):
            self.player_overlay_hide_timer.start(2800)

    def schedule_player_overlay_hide(self):
        if hasattr(self, "player_overlay_hide_timer"):
            self.player_overlay_hide_timer.start(1200)

    def hide_player_overlay(self):
        if not hasattr(self, "player_overlay") or not self.current_url:
            return
        if self.player_overlay_hovered:
            self.schedule_player_overlay_hide()
            return
        self.player_overlay.hide()
        if hasattr(self, "progress_preview"):
            self.progress_preview.hide()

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

    # ---------- PLAYBACK CONTROLS ----------

    def toggle_pause(self):
        try:
            if self.is_live_playback() and self.live_reconnect_in_progress:
                return
            self.is_paused = not self.is_paused
            self.player.pause = self.is_paused
            self.pause_btn.setText("Resume" if self.is_paused else "Pause")
            self.set_status("Paused." if self.is_paused else f"Playing: {self.current_name}")
        except Exception as e:
            self.set_status(f"Pause error: {repr(e)}")

    def stop_playback(self):
        try:
            self.save_current_watch_progress(force=True)
            self.player.stop()
            self.current_uid = ""
            self.current_media_type = ""
            self.current_resume_target = 0
            self.current_stream_id = 0
            self.current_container_extension = ""
            self.current_parent_uid = ""
            self.current_season_label = ""
            self.current_episode_label = ""
            self.current_series_item = None
            self.current_episode_playlist = []
            self.current_episode_index = -1
            self.next_episode_item = None
            self.next_episode_raw = None
            self.live_reconnect_in_progress = False
            self.is_paused = False
            self.pause_btn.setText("Pause")
            self.set_status("Stopped.")
        except Exception as e:
            self.set_status(f"Stop error: {repr(e)}")

    def seek_relative(self, seconds: int):
        if self.is_live_playback():
            self.set_status("Live TV cannot be skipped.")
            return
        try:
            self.player.seek(seconds, reference="relative")
            sign = "+" if seconds > 0 else ""
            self.set_status(f"Seek {sign}{seconds}s")
        except Exception as e:
            self.set_status(f"Seek not available for this stream: {repr(e)}")

    def set_volume(self, value: int):
        try:
            if value > 0:
                self.last_volume = value
                self.is_muted = False
            self.player.volume = value
        except Exception:
            pass

    def toggle_mute(self):
        try:
            self.is_muted = not self.is_muted
            if self.is_muted:
                self.last_volume = max(1, self.volume_slider.value())
                self.player.mute = True
                self.set_status("Muted.")
            else:
                self.player.mute = False
                self.player.volume = self.last_volume
                self.volume_slider.blockSignals(True)
                self.volume_slider.setValue(self.last_volume)
                self.volume_slider.blockSignals(False)
                self.set_status(f"Volume: {self.last_volume}")
        except Exception as e:
            self.set_status(f"Mute error: {repr(e)}")

    def is_live_playback(self) -> bool:
        return self.current_media_type == "live"

    def _player_bool(self, name: str) -> bool:
        try:
            return bool(getattr(self.player, name))
        except Exception:
            return False

    def watch_live_stream(self):
        if not self.is_live_playback() or not self.current_url or self.is_paused:
            return

        now = time.monotonic()
        try:
            pos = float(self.player.time_pos or 0)
        except Exception:
            pos = 0

        if abs(pos - self.live_last_pos) > 0.25:
            self.live_last_pos = pos
            self.live_last_progress_at = now
            return

        if self.live_last_progress_at <= 0:
            self.live_last_progress_at = now
            return

        eof_reached = self._player_bool("eof_reached")
        idle_active = self._player_bool("idle_active") or self._player_bool("core_idle")
        stalled_for = now - self.live_last_progress_at

        if eof_reached or idle_active:
            self.reconnect_live_stream("stream ended")
        elif stalled_for >= 25:
            self.reconnect_live_stream("stream stalled")

    def reconnect_live_stream(self, reason: str):
        if self.live_reconnect_in_progress or not self.current_url:
            return

        self.live_reconnect_in_progress = True
        url = self.current_url
        name = self.current_name or "Live TV"
        self.set_status(f"Reconnecting {name} ({reason})...")
        log(f"[LIVE RECONNECT] {reason}: {name} -> {url}")

        try:
            target_frame = self.fullscreen_window.video_frame if self.is_video_fullscreen and self.fullscreen_window else self.video_surface
            target_frame.update()
            self.player.wid = int(target_frame.winId())
            self.player.stop()
            self.player.play(url)
            self.player.volume = self.volume_slider.value()
            self.player.mute = self.is_muted
            self.is_paused = False
            self.pause_btn.setText("Pause")
        except Exception as e:
            self.set_status(f"Live reconnect failed: {repr(e)}")
            log(f"[LIVE RECONNECT ERROR] {repr(e)}")
        finally:
            self.live_last_pos = 0
            self.live_last_progress_at = time.monotonic()
            QTimer.singleShot(5000, self._clear_live_reconnect_guard)

    def _clear_live_reconnect_guard(self):
        self.live_reconnect_in_progress = False

    def save_current_watch_progress(self, force: bool = False):
        if self.current_media_type not in ("movie", "episode") or not self.current_uid:
            return
        if self.current_uid in self.watch_progress_suppressed:
            return

        try:
            pos = float(self.player.time_pos or 0)
            dur = float(self.player.duration or 0)
        except Exception:
            return

        if dur <= 60 or pos <= 20:
            return

        remaining = dur - pos
        if remaining <= 45:
            if self.current_uid in self.watch_progress:
                self.watch_progress.pop(self.current_uid, None)
                save_json_state("watch_progress", self.watch_progress)
            return

        self.watch_progress[self.current_uid] = {
            "position": pos,
            "duration": dur,
            "updated_at": time.time(),
            "name": self.current_name,
            "media_type": self.current_media_type,
            "stream_id": self.current_stream_id,
            "container_extension": self.current_container_extension,
            "parent_uid": self.current_parent_uid,
            "season_label": self.current_season_label,
            "episode_label": self.current_episode_label,
            "image_path": self.current_art_path,
            "next_episode_uid": self.next_episode_item.uid if self.next_episode_item else "",
            "next_episode_label": self.next_episode_item.episode_label if self.next_episode_item else "",
        }
        save_json_state("watch_progress", self.watch_progress)

    def resume_current_after_load(self):
        target = self.current_resume_target
        if target <= 10 or self.current_media_type not in ("movie", "episode"):
            return

        try:
            dur = float(self.player.duration or 0)
            if dur > 0 and target < dur - 30:
                self.player.time_pos = target
                self.set_status(f"Resumed {self.current_name} at {self.format_time(target)}")
                self.current_resume_target = 0
        except Exception as e:
            log(f"[RESUME ERROR] {repr(e)}")

    def update_main_progress(self):
        if not hasattr(self, "main_progress"):
            return

        try:
            pos = self.player.time_pos or 0
            dur = self.player.duration or 0

            if self.is_live_playback():
                self.main_progress.blockSignals(True)
                self.main_progress.setValue(0)
                self.main_progress.setEnabled(False)
                self.main_progress.blockSignals(False)
                self.main_time_label.setText("Live")
                self.update_next_episode_prompt(pos, dur)
            elif dur > 0:
                self.main_progress.setEnabled(True)
                self.main_progress.blockSignals(True)
                self.main_progress.setValue(int((pos / dur) * 1000))
                self.main_progress.blockSignals(False)
                self.main_time_label.setText(f"{self.format_time(pos)} / {self.format_time(dur)}")
                self.update_next_episode_prompt(pos, dur)
            else:
                self.main_progress.setEnabled(True)
                self.main_time_label.setText(f"{self.format_time(pos)} / 00:00")
                self.update_next_episode_prompt(pos, dur)

            self.pause_btn.setText("Resume" if self.is_paused else "Pause")
        except Exception:
            pass

    def update_next_episode_prompt(self, pos: float, dur: float):
        has_next = self.current_media_type == "episode" and self.next_episode_item is not None
        if hasattr(self, "next_episode_btn"):
            self.next_episode_btn.setVisible(has_next)
            if has_next:
                self.next_episode_btn.setText("Next Episode")

        if not hasattr(self, "next_episode_prompt"):
            return

        should_show = has_next and dur > 0 and (dur - pos) <= 90
        if should_show:
            self.next_episode_prompt_label.setText(f"Up next: {self.next_episode_item.episode_label or self.next_episode_item.name}")
            self.position_next_episode_prompt()
            self.next_episode_prompt.show()
            self.next_episode_prompt.raise_()
            self.show_player_overlay()
        else:
            self.next_episode_prompt.hide()

    def seek_to_main_slider(self):
        if self.is_live_playback():
            return
        try:
            dur = self.player.duration or 0
            if dur > 0:
                self.player.time_pos = (self.main_progress.value() / 1000) * dur
        except Exception:
            pass

    def main_progress_mouse_press(self, event):
        if self.is_live_playback():
            return
        self.seek_main_from_mouse(event)
        QSlider.mousePressEvent(self.main_progress, event)

    def main_progress_mouse_move(self, event):
        self.show_progress_preview(event)
        QSlider.mouseMoveEvent(self.main_progress, event)

    def main_progress_mouse_leave(self, event):
        if hasattr(self, "progress_preview"):
            self.progress_preview.hide()
        QSlider.leaveEvent(self.main_progress, event)

    def seek_main_from_mouse(self, event):
        if self.is_live_playback():
            return
        try:
            dur = self.player.duration or 0
            if dur <= 0:
                return
            ratio = max(0, min(1, event.position().x() / self.main_progress.width()))
            self.player.time_pos = ratio * dur
        except Exception:
            pass

    def show_progress_preview(self, event):
        if not hasattr(self, "progress_preview"):
            return

        try:
            dur = self.player.duration or 0
            preview_seconds = 0
            if dur <= 0:
                self.preview_time.setText("Live")
            elif self.is_live_playback():
                self.preview_time.setText("Live")
            else:
                ratio = max(0, min(1, event.position().x() / self.main_progress.width()))
                preview_seconds = ratio * dur
                self.preview_time.setText(self.format_time(preview_seconds))

            thumb_path = self.get_or_request_thumbnail(preview_seconds) if dur > 0 and not self.is_live_playback() else ""
            image_path = thumb_path or self.current_art_path

            if image_path and os.path.exists(image_path):
                pixmap = QPixmap(image_path)
                if not pixmap.isNull():
                    scaled = pixmap.scaled(self.preview_image.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    self.preview_image.setPixmap(scaled)
                else:
                    self.preview_image.setText("Generating...")
            else:
                self.preview_image.setText("Generating...")

            local_x = self.main_progress.mapTo(self.video_frame, QPoint(int(event.position().x()), 0)).x()
            x = max(8, min(self.video_frame.width() - self.progress_preview.width() - 8, local_x - self.progress_preview.width() // 2))
            y = max(8, self.video_frame.height() - self.player_overlay.height() - self.progress_preview.height() - 8)
            self.progress_preview.move(x, y)
            self.progress_preview.show()
            self.progress_preview.raise_()
            self.player_overlay.raise_()
        except Exception:
            pass

    def get_or_request_thumbnail(self, seconds: float) -> str:
        if not self.current_url or self.is_live_playback():
            return ""

        path = thumbnail_cache_path(self.current_url, seconds)
        if os.path.exists(path):
            return path

        bucket = thumbnail_bucket(seconds)
        request_key = f"{self.current_url}|{bucket}"
        if request_key in self.thumbnail_requested:
            return ""

        self.thumbnail_requested.add(request_key)
        url = self.current_url

        def worker():
            if generate_video_thumbnail(url, bucket, path):
                signals.thumbnail_loaded.emit(path, self.format_time(bucket))

        threading.Thread(target=worker, daemon=True).start()
        return ""

    def refresh_subtitle_tracks(self):
        if not self.current_url or not hasattr(self, "subtitle_combo"):
            return

        try:
            tracks = self.player.track_list or []
        except Exception:
            return

        subtitle_tracks = []
        for track in tracks:
            try:
                if track.get("type") != "sub":
                    continue
                track_id = track.get("id")
                if track_id is None:
                    continue
                title = track.get("title") or track.get("lang") or f"Subtitle {track_id}"
                lang = track.get("lang")
                label = f"{title} ({lang})" if lang and lang not in str(title) else str(title)
                subtitle_tracks.append((track_id, label))
            except Exception:
                continue

        if subtitle_tracks == self.subtitle_tracks:
            return

        current_sid = None
        try:
            current_sid = self.player.sid
        except Exception:
            pass

        self.subtitle_tracks = subtitle_tracks
        self.syncing_subtitle_combo = True
        self.subtitle_combo.blockSignals(True)
        self.subtitle_combo.clear()
        self.subtitle_combo.addItem("Off", None)
        for track_id, label in subtitle_tracks:
            self.subtitle_combo.addItem(label, track_id)

        idx = self.subtitle_combo.findData(current_sid)
        self.subtitle_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.subtitle_combo.blockSignals(False)
        self.syncing_subtitle_combo = False

    def on_subtitle_selected(self):
        if self.syncing_subtitle_combo:
            return

        track_id = self.subtitle_combo.currentData()
        try:
            if track_id is None:
                self.player.sid = "no"
                self.player.sub_visibility = False
                self.set_status(f"Subtitles off. Playing: {self.current_name}")
            else:
                self.player.sub_visibility = True
                self.player.sid = track_id
                self.set_status(f"Subtitles on: {self.subtitle_combo.currentText()}")
        except Exception as e:
            self.set_status(f"Subtitle error: {repr(e)}")

    def force_subtitles_off(self):
        try:
            self.player.sid = "no"
            self.player.sub_visibility = False
        except Exception:
            pass

        if hasattr(self, "subtitle_combo"):
            self.syncing_subtitle_combo = True
            self.subtitle_combo.blockSignals(True)
            self.subtitle_combo.setCurrentIndex(0)
            self.subtitle_combo.blockSignals(False)
            self.syncing_subtitle_combo = False

    def toggle_subtitles(self):
        if not hasattr(self, "subtitle_combo"):
            return

        try:
            visible = bool(self.player.sub_visibility)
        except Exception:
            visible = self.subtitle_combo.currentData() is not None

        if visible:
            self.subtitle_combo.setCurrentIndex(0)
            self.on_subtitle_selected()
            return

        if self.subtitle_combo.count() > 1:
            self.subtitle_combo.setCurrentIndex(1)
            self.on_subtitle_selected()
        else:
            self.set_status("No subtitle tracks found yet.")

    def enter_video_fullscreen(self):
        if not self.current_url:
            self.set_status("Play something first before fullscreen.")
            return

        if self.is_video_fullscreen:
            return

        self.is_video_fullscreen = True
        self.fullscreen_window = FullscreenVideoWindow(self)
        self.fullscreen_window.showFullScreen()

        def attach():
            try:
                self.fullscreen_window.video_frame.update()
                hwnd = self.fullscreen_window.video_frame.winId()
                self.player.wid = int(hwnd)
                self.set_status("Fullscreen video. Press Esc to exit.")
            except Exception as e:
                self.set_status(f"Fullscreen error: {repr(e)}")

        QApplication.instance().postEvent(self, _CallEvent(attach))

    def exit_video_fullscreen(self):
        if not self.is_video_fullscreen:
            return

        self.is_video_fullscreen = False

        try:
            target = self.video_surface if hasattr(self, "video_surface") else self.video_frame
            target.update()
            hwnd = target.winId()
            self.player.wid = int(hwnd)
        except Exception as e:
            self.set_status(f"Exit fullscreen attach error: {repr(e)}")

        if self.fullscreen_window:
            win = self.fullscreen_window
            self.fullscreen_window = None
            win.hide()
            win.deleteLater()

        self.set_status(f"Playing: {self.current_name}")

    # ---------- DATA LOADING ----------

    def _ensure_section_loaded(self, section: str, force_refresh: bool = False):
        if section in self.loaded_sections or section in self.loading_sections:
            if not force_refresh:
                self.apply_filters()
                return

        if section in self.loading_sections:
            self.set_status(f"Already refreshing {self.section_label(section)}...")
            return

        cached = None if force_refresh else load_items_cache(section)
        if cached is not None:
            self._store_section_items(section, cached)
            signals.data_loaded.emit(section, cached, True)

        self.loading_sections.add(section)
        threading.Thread(target=self._load_section_data, args=(section,), daemon=True).start()

    @staticmethod
    def section_label(section: str) -> str:
        return {"live": "Live TV", "movie": "movies", "series": "series"}.get(section, section)

    def refresh_current_section(self):
        section = self.type_combo.currentData()
        self.set_status(f"Refreshing {self.section_label(section)}...")
        self._ensure_section_loaded(section, force_refresh=True)

    def _load_section_data(self, section: str):
        try:
            labels = {"live": "Live TV", "movie": "movies", "series": "series"}
            if self.items_by_type.get(section):
                signals.status.emit(f"Showing cached {labels.get(section, section)} while refreshing...")
            else:
                signals.status.emit(f"Loading {labels.get(section, section)}...")
            log(f"[LOAD] Loading section={section}")

            if section == "live":
                raw_items = get_live_streams()
                cat_map = self._make_cat_map(get_live_categories(), "Live")
                items = self._build_live_items(raw_items, cat_map)
            elif section == "movie":
                raw_items = get_vod_streams()
                cat_map = self._make_cat_map(get_vod_categories(), "Movie")
                items = self._build_movie_items(raw_items, cat_map)
            else:
                raw_items = get_series()
                cat_map = self._make_cat_map(get_series_categories(), "Series")
                items = self._build_series_items(raw_items, cat_map)

            save_items_cache(section, items)
            signals.data_loaded.emit(section, items, False)
            signals.status.emit(f"Loaded {len(items)} {labels.get(section, section)}.")
        except Exception as e:
            log(f"[LOAD ERROR] {section}: {repr(e)}")
            signals.status.emit(f"Load error: {repr(e)}")
        finally:
            self.loading_sections.discard(section)

    def _build_live_items(self, raw_items, cat_map):
        items: List[MediaItem] = []
        for ch in raw_items:
            sid = ch.get("stream_id")
            if sid is None:
                continue
            cid = str(ch.get("category_id") or "").strip()
            items.append(MediaItem(
                uid=f"live:{sid}",
                name=ch.get("name") or "Unnamed Channel",
                stream_id=int(sid),
                category_id=cid,
                category_name=cat_map.get(cid, "Uncategorised"),
                media_type="live",
                stream_icon=ch.get("stream_icon") or "",
                image_path=cached_image_for_url(ch.get("stream_icon") or ""),
            ))
        return items

    def _build_movie_items(self, raw_items, cat_map):
        items: List[MediaItem] = []
        for movie in raw_items:
            sid = movie.get("stream_id")
            if sid is None:
                continue
            cid = str(movie.get("category_id") or "").strip()
            items.append(MediaItem(
                uid=f"movie:{sid}",
                name=movie.get("name") or "Unnamed Movie",
                stream_id=int(sid),
                category_id=cid,
                category_name=cat_map.get(cid, "Uncategorised"),
                media_type="movie",
                stream_icon=movie.get("stream_icon") or movie.get("cover") or "",
                container_extension=movie.get("container_extension") or "",
                image_path=cached_image_for_url(movie.get("stream_icon") or movie.get("cover") or ""),
            ))
        return items

    def _build_series_items(self, raw_items, cat_map):
        items: List[MediaItem] = []
        for show in raw_items:
            series_id = show.get("series_id")
            if series_id is None:
                continue
            cid = str(show.get("category_id") or "").strip()
            items.append(MediaItem(
                uid=f"series:{series_id}",
                name=show.get("name") or "Unnamed Series",
                stream_id=int(series_id),
                category_id=cid,
                category_name=cat_map.get(cid, "Uncategorised"),
                media_type="series",
                stream_icon=show.get("cover") or "",
                image_path=cached_image_for_url(show.get("cover") or ""),
            ))
        return items

    def _build_episode_item(self, series_item: MediaItem, raw_episode, season_name: str, row_num: int) -> Optional[MediaItem]:
        if not isinstance(raw_episode, dict):
            return None

        episode_id = raw_episode.get("id") or raw_episode.get("episode_id") or raw_episode.get("stream_id")
        if episode_id is None:
            return None

        title = (
            raw_episode.get("title")
            or raw_episode.get("name")
            or raw_episode.get("episode_name")
            or f"Episode {row_num}"
        )
        ep_num = raw_episode.get("episode_num") or raw_episode.get("episode") or row_num
        try:
            ep_label = f"E{int(ep_num):02d}"
        except Exception:
            ep_label = f"E{row_num:02d}"

        season_number = raw_episode.get("season") or raw_episode.get("season_number") or season_name
        try:
            season_label = f"Season {int(season_number):02d}"
        except Exception:
            season_label = str(season_name or "Season")

        display_name = f"{series_item.name} - {season_label} {ep_label}: {title}"
        poster = raw_episode.get("movie_image") or raw_episode.get("cover") or series_item.stream_icon
        log(f"[EPISODE MAP] {series_item.name} {season_label} {ep_label} id={episode_id} title={title}")
        return MediaItem(
            uid=f"episode:{series_item.stream_id}:{episode_id}",
            name=display_name,
            stream_id=int(episode_id),
            category_id=series_item.category_id,
            category_name=series_item.category_name,
            media_type="episode",
            stream_icon=poster or "",
            container_extension=raw_episode.get("container_extension") or "mp4",
            image_path=cached_image_for_url(poster or ""),
            parent_uid=series_item.uid,
            season_label=season_label,
            episode_label=f"{season_label} {ep_label}: {title}",
        )

    @staticmethod
    def _episode_sort_key(raw_episode, fallback_index: int):
        if not isinstance(raw_episode, dict):
            return (fallback_index, "")
        for key in ("episode_num", "episode", "episode_number"):
            value = raw_episode.get(key)
            try:
                return (int(value), str(raw_episode.get("title") or ""))
            except Exception:
                pass
        title = str(raw_episode.get("title") or raw_episode.get("name") or "")
        import re
        match = re.search(r"S\d+\s*E(\d+)", title, re.IGNORECASE)
        if match:
            return (int(match.group(1)), title)
        return (fallback_index, title)

    @staticmethod
    def _season_sort_key(name: str):
        import re
        match = re.search(r"(\d+)", str(name))
        return (int(match.group(1)) if match else 999, str(name))

    def build_series_episode_groups(self, series_item: MediaItem, info) -> Dict[str, list]:
        episodes = info.get("episodes", {}) if isinstance(info, dict) else {}
        groups: Dict[str, list] = {}

        if isinstance(episodes, dict):
            iterable = sorted(episodes.items(), key=lambda entry: self._season_sort_key(entry[0]))
        elif isinstance(episodes, list):
            iterable = [("Season 01", episodes)]
        else:
            iterable = []

        for season_name, raw_list in iterable:
            if not isinstance(raw_list, list):
                continue
            season_items = []
            sorted_raw = sorted(enumerate(raw_list, 1), key=lambda pair: self._episode_sort_key(pair[1], pair[0]))
            for idx, raw_episode in sorted_raw:
                episode = self._build_episode_item(series_item, raw_episode, str(season_name), idx)
                if episode:
                    season_items.append((episode, raw_episode))
                    self.item_by_uid[episode.uid] = episode
            if season_items:
                label = season_items[0][0].season_label or str(season_name)
                groups[label] = season_items
        return groups

    @staticmethod
    def _make_cat_map(raw, prefix):
        out = {}
        for c in raw:
            cid = str(c.get("category_id", "")).strip()
            cname = (c.get("category_name") or "").strip()
            if cid:
                out[cid] = cname or f"{prefix} Category {cid}"
        return out

    def on_data_loaded(self, section: str, items: List[MediaItem], from_cache: bool):
        log(f"[UI] on_data_loaded section={section} items={len(items)} cache={from_cache}")
        self._store_section_items(section, items)
        self.section_from_cache[section] = from_cache
        if from_cache:
            try:
                path = core.cache_path(section)
                self.last_updated[section] = os.path.getmtime(path) if os.path.exists(path) else None
            except Exception:
                self.last_updated[section] = None
        else:
            self.last_updated[section] = time.time()
        if self.type_combo.currentData() == section:
            self.apply_filters()

    def _store_section_items(self, section: str, items: List[MediaItem]):
        self.items_by_type[section] = items
        self.loaded_sections.add(section)
        self.item_by_uid = {
            item.uid: item
            for section_items in self.items_by_type.values()
            for item in section_items
        }
        self.items = [item for section_items in self.items_by_type.values() for item in section_items]

    def on_epg_loaded(self, uid: str, now_title: str, next_title: str):
        item = self.item_by_uid.get(uid)
        if item:
            item.now_title = now_title
            item.next_title = next_title
        self.list_model.update_item(uid)

    def on_image_loaded(self, uid: str, path: str):
        item = self.item_by_uid.get(uid)
        if not item:
            return
        item.image_path = path
        pixmap = QPixmap(path)
        if not pixmap.isNull():
            POSTER_PIXMAPS[path] = pixmap
        self.list_model.update_item(uid)

    def on_thumbnail_loaded(self, path: str, label: str):
        if not path or not os.path.exists(path):
            return
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return

        if hasattr(self, "preview_image") and hasattr(self, "progress_preview") and self.progress_preview.isVisible():
            self.preview_image.setPixmap(pixmap.scaled(
                self.preview_image.size(),
                Qt.KeepAspectRatioByExpanding,
                Qt.SmoothTransformation
            ))

        if self.fullscreen_window and hasattr(self.fullscreen_window, "progress_preview"):
            preview = self.fullscreen_window.progress_preview
            image = self.fullscreen_window.preview_image
            if preview.isVisible():
                image.setPixmap(pixmap.scaled(
                    image.size(),
                    Qt.KeepAspectRatioByExpanding,
                    Qt.SmoothTransformation
                ))

    def set_status(self, text: str):
        self.status_label.setText(text)
        log(f"[STATUS] {text}")

    def fetch_account_expiry(self):
        def worker():
            payload = get_account_info()
            text = self.format_account_expiry(payload)
            if text:
                QApplication.instance().postEvent(self, _CallEvent(lambda: self.subscription_label.setText(text)))

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def format_account_expiry(payload) -> str:
        user_info = payload.get("user_info") if isinstance(payload, dict) else {}
        if not isinstance(user_info, dict):
            return ""

        raw_expiry = user_info.get("exp_date")
        if raw_expiry in (None, "", "0", 0):
            return ""

        try:
            expires_at = datetime.fromtimestamp(int(raw_expiry)).astimezone()
        except Exception:
            return ""

        label = expires_at.strftime("%d %b %Y %H:%M")
        tz_name = expires_at.tzname()
        if tz_name:
            label = f"{label} {tz_name}"
        return f"Subscription expires: {label}"

    def last_updated_text(self, section: str) -> str:
        ts = self.last_updated.get(section)
        if not ts:
            return "not updated yet"
        try:
            return time.strftime("%d %b %H:%M", time.localtime(ts))
        except Exception:
            return "unknown"

    def clear_filters(self):
        self.search_edit.clear()
        self.category_combo.setCurrentIndex(0)
        self.apply_filters()

    def _make_category_item(self, name: str, category_id: Optional[str]) -> QListWidgetItem:
        item = QListWidgetItem(name)
        item.setData(Qt.UserRole, category_id)
        return item

    def _sync_category_controls(self, category_map, current_category):
        self.syncing_category_controls = True
        selected_type = self.type_combo.currentData()

        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        self.category_combo.addItem("All", None)

        self.category_list.blockSignals(True)
        self.category_list.clear()
        self.category_list.addItem(self._make_category_item("All", None))

        special_categories = []
        if selected_type == "live":
            special_categories.append(("Favourites", "__favorites__"))
        elif selected_type in ("movie", "series"):
            special_categories.append(("Continue Watching", "__continue__"))

        for name, cid in special_categories:
            self.category_combo.addItem(name, cid)
            self.category_list.addItem(self._make_category_item(name, cid))

        for cid, name in sorted(category_map.items(), key=category_sort_key):
            self.category_combo.addItem(name, cid)
            self.category_list.addItem(self._make_category_item(name, cid))

        combo_idx = self.category_combo.findData(current_category)
        if combo_idx < 0:
            combo_idx = 0
            current_category = None
        self.category_combo.setCurrentIndex(combo_idx)

        for row in range(self.category_list.count()):
            rail_item = self.category_list.item(row)
            if rail_item.data(Qt.UserRole) == current_category:
                self.category_list.setCurrentRow(row)
                break

        self.category_list.blockSignals(False)
        self.category_combo.blockSignals(False)
        self.syncing_category_controls = False
        return current_category

    def on_category_combo_changed(self):
        if self.syncing_category_controls:
            return
        selected_category = self.category_combo.currentData()
        self.category_list.blockSignals(True)
        for row in range(self.category_list.count()):
            item = self.category_list.item(row)
            if item.data(Qt.UserRole) == selected_category:
                self.category_list.setCurrentRow(row)
                break
        self.category_list.blockSignals(False)
        self.apply_filters()

    def on_category_list_changed(self, current, previous):
        if self.syncing_category_controls or current is None:
            return
        selected_category = current.data(Qt.UserRole)
        self.category_combo.blockSignals(True)
        idx = self.category_combo.findData(selected_category)
        self.category_combo.setCurrentIndex(max(idx, 0))
        self.category_combo.blockSignals(False)
        self.apply_filters()

    def on_type_changed(self):
        self.category_combo.setCurrentIndex(0)
        self._ensure_section_loaded(self.type_combo.currentData())
        self.apply_filters()

    def schedule_filter(self):
        self.search_timer.start(180)

    def series_continue_parent_uids(self) -> set:
        return {
            str(progress.get("parent_uid"))
            for progress in self.watch_progress.values()
            if isinstance(progress, dict) and progress.get("media_type") == "episode" and progress.get("parent_uid")
        }

    def latest_series_progress(self, parent_uid: str) -> dict:
        matches = [
            progress for progress in self.watch_progress.values()
            if isinstance(progress, dict)
            and progress.get("media_type") == "episode"
            and progress.get("parent_uid") == parent_uid
        ]
        if not matches:
            return {}
        return max(matches, key=lambda progress: float(progress.get("updated_at") or 0))

    def series_resume_text(self, parent_uid: str) -> str:
        progress = self.latest_series_progress(parent_uid)
        if not progress:
            return "Choose a season and episode."
        label = progress.get("episode_label") or progress.get("name") or "Episode"
        return f"Continue: {label} at {self.format_time(progress.get('position') or 0)}"

    def next_episode_uid_for_series(self, parent_uid: str) -> str:
        progress = self.latest_series_progress(parent_uid)
        return str(progress.get("next_episode_uid") or "")

    def apply_filters(self):
        if not hasattr(self, "type_combo"):
            return

        search = self.search_edit.text().strip().lower()
        selected_type = self.type_combo.currentData()
        selected_category = self.category_combo.currentData()
        source_items = list(self.items_by_type.get(selected_type, []))
        series_continue_uids = self.series_continue_parent_uids() if selected_type == "series" else set()

        category_map = {}
        for item in source_items:
            category_map[item.category_id] = item.category_name or "Uncategorised"

        current_category = selected_category
        selected_category = self._sync_category_controls(category_map, current_category)

        filtered = []
        for item in source_items:
            if selected_category == "__favorites__" and item.uid not in self.favourite_live_uids:
                continue
            if selected_category == "__continue__" and selected_type == "series" and item.uid not in series_continue_uids:
                continue
            if selected_category == "__continue__" and selected_type != "series" and item.uid not in self.watch_progress:
                continue
            if selected_category not in (None, "__favorites__", "__continue__") and item.category_id != selected_category:
                continue
            if search and search not in item.name_lower:
                continue
            filtered.append(item)

        def list_sort_key(item: MediaItem):
            if selected_type == "live":
                return (0 if item.uid in self.favourite_live_uids else 1, item.name_lower)
            if selected_type in ("movie", "series"):
                progress = self.latest_series_progress(item.uid) if selected_type == "series" else self.watch_progress.get(item.uid, {})
                has_progress = bool(progress) if selected_type == "series" else item.uid in self.watch_progress
                return (-float(progress.get("updated_at") or 0), item.name_lower) if has_progress else (1, item.name_lower)
            return (1, item.name_lower)

        filtered.sort(key=list_sort_key)
        self.filtered_items = filtered
        self.list_model.set_items(filtered)
        self.schedule_visible_epg_fetch()
        self.schedule_visible_image_fetch()

        label = {"live": "channels", "movie": "movies", "series": "series"}.get(selected_type, "items")
        if selected_type in self.loading_sections and not filtered:
            self.set_status(f"Loading {label}...")
        elif selected_type in self.loading_sections:
            self.set_status(
                f"Showing {len(filtered)} cached {label}. Refreshing... Last updated {self.last_updated_text(selected_type)}."
            )
        else:
            source = "cached " if self.section_from_cache.get(selected_type) else ""
            self.set_status(
                f"Showing {len(filtered)} {source}{label}. Last updated {self.last_updated_text(selected_type)}."
            )

    def schedule_visible_epg_fetch(self):
        QTimer.singleShot(80, self.fetch_visible_epg)

    def visible_window_items(self, before=10, after=20) -> List[MediaItem]:
        if not self.filtered_items:
            return []

        first_index = self.media_list.indexAt(QPoint(0, 0))
        last_index = self.media_list.indexAt(QPoint(0, self.media_list.viewport().height() - 1))
        first_row = first_index.row() if first_index.isValid() else 0
        last_row = last_index.row() if last_index.isValid() else min(len(self.filtered_items) - 1, 40)
        first_row = max(0, first_row - before)
        last_row = min(len(self.filtered_items) - 1, last_row + after)
        return self.filtered_items[first_row:last_row + 1]

    def fetch_visible_epg(self):
        if self.type_combo.currentData() != "live" or not self.filtered_items:
            return

        visible_items = [
            item for item in self.visible_window_items()
            if item.media_type == "live" and item.uid not in self.epg_requested
        ][:MAX_EPG_FETCH]
        if not visible_items:
            return

        for item in visible_items:
            self.epg_requested.add(item.uid)

        def epg_worker(items):
            log(f"[EPG] Fetch visible count={len(items)}")
            for item in items:
                listings = get_epg_for_stream(item.stream_id, limit=2)
                now_title = decode_epg_text(listings[0].get("title", "")) if listings else ""
                next_title = decode_epg_text(listings[1].get("title", "")) if len(listings) > 1 else ""
                signals.epg_loaded.emit(item.uid, now_title, next_title)

        threading.Thread(target=epg_worker, args=(visible_items,), daemon=True).start()

    def schedule_visible_image_fetch(self):
        QTimer.singleShot(120, self.fetch_visible_images)

    def fetch_visible_images(self):
        candidates = []
        for item in self.visible_window_items(before=6, after=14):
            if not item.stream_icon:
                continue
            if item.image_path and os.path.exists(item.image_path):
                if item.image_path not in POSTER_PIXMAPS:
                    pixmap = QPixmap(item.image_path)
                    if not pixmap.isNull():
                        POSTER_PIXMAPS[item.image_path] = pixmap
                        self.list_model.update_item(item.uid)
                continue
            if item.uid in self.image_requested:
                continue
            candidates.append(item)
            if len(candidates) >= MAX_IMAGE_FETCH:
                break

        if not candidates:
            return

        for item in candidates:
            self.image_requested.add(item.uid)

        def image_worker(items):
            os.makedirs(core.IMAGE_CACHE_DIR, exist_ok=True)
            for item in items:
                path = image_cache_path(item.stream_icon)
                if not os.path.exists(path):
                    try:
                        r = requests.get(item.stream_icon, timeout=8)
                        r.raise_for_status()
                        if not r.content:
                            continue
                        tmp_path = path + ".tmp"
                        with open(tmp_path, "wb") as f:
                            f.write(r.content)
                        os.replace(tmp_path, path)
                    except Exception as e:
                        log(f"[IMAGE ERROR] {item.uid}: {repr(e)}")
                        continue
                signals.image_loaded.emit(item.uid, path)

        threading.Thread(target=image_worker, args=(candidates,), daemon=True).start()

    def play_index(self, index: QModelIndex):
        item = self.list_model.item_at(index.row())
        if item:
            self.play_stream(item.uid)

    def show_media_context_menu(self, point):
        index = self.media_list.indexAt(point)
        item = self.list_model.item_at(index.row()) if index.isValid() else None
        if not item:
            return

        menu = QMenu(self)
        if item.media_type == "live":
            is_favourite = item.uid in self.favourite_live_uids
            label = "Remove from Favourites" if is_favourite else "Add to Favourites"
            action = QAction(label, menu)
            action.triggered.connect(lambda checked=False, uid=item.uid: self.toggle_live_favourite(uid))
            menu.addAction(action)
        elif item.media_type == "series" and item.uid in self.series_continue_parent_uids():
            action = QAction("Remove from Continue Watching", menu)
            action.triggered.connect(lambda checked=False, uid=item.uid: self.remove_series_continue_watching(uid))
            menu.addAction(action)
        elif item.media_type in ("movie", "episode") and item.uid in self.watch_progress:
            action = QAction("Remove from Continue Watching", menu)
            action.triggered.connect(lambda checked=False, uid=item.uid: self.remove_continue_watching(uid))
            menu.addAction(action)

        if not menu.actions():
            return
        menu.exec(self.media_list.viewport().mapToGlobal(point))

    def toggle_live_favourite(self, uid: str):
        item = self.item_by_uid.get(uid)
        if not item or item.media_type != "live":
            return

        if uid in self.favourite_live_uids:
            self.favourite_live_uids.remove(uid)
            self.set_status(f"Removed from favourites: {item.name}")
        else:
            self.favourite_live_uids.add(uid)
            self.set_status(f"Added to favourites: {item.name}")

        save_json_state("live_favourites", sorted(self.favourite_live_uids))
        self.apply_filters()

    def remove_continue_watching(self, uid: str):
        item = self.item_by_uid.get(uid)
        if uid not in self.watch_progress:
            return

        self.watch_progress.pop(uid, None)
        self.watch_progress_suppressed.add(uid)
        save_json_state("watch_progress", self.watch_progress)
        if self.current_uid == uid:
            self.current_resume_target = 0
        self.apply_filters()
        self.set_status(f"Removed from Continue Watching: {item.name if item else uid}")

    def remove_series_continue_watching(self, parent_uid: str):
        removed = [
            uid for uid, progress in self.watch_progress.items()
            if isinstance(progress, dict) and progress.get("media_type") == "episode" and progress.get("parent_uid") == parent_uid
        ]
        for uid in removed:
            self.watch_progress.pop(uid, None)
            self.watch_progress_suppressed.add(uid)
        save_json_state("watch_progress", self.watch_progress)
        self.apply_filters()
        item = self.item_by_uid.get(parent_uid)
        self.set_status(f"Removed from Continue Watching: {item.name if item else parent_uid}")

    def play_stream(self, uid: str):
        item = self.item_by_uid.get(uid)
        if not item:
            return

        if item.media_type == "series":
            self.open_series_episodes(item)
            return

        self.set_status(f"Resolving: {item.name}...")

        def worker():
            url, subtitles = choose_working_stream(item)

            if not url:
                signals.status.emit(f"Failed to resolve: {item.name}")
                return

            self._start_playback(item.uid, item.name, url, subtitles, item.image_path, item.media_type, item)

        threading.Thread(target=worker, daemon=True).start()

    def open_series_episodes(self, series_item: MediaItem):
        self.set_status(f"Loading episodes: {series_item.name}...")

        def worker():
            try:
                info = get_series_info(series_item.stream_id)
                groups = self.build_series_episode_groups(series_item, info)
            except Exception as e:
                log(f"[SERIES EPISODES ERROR] {series_item.name}: {repr(e)}")
                groups = {}

            def show_dialog():
                if not groups:
                    self.set_status(f"No episodes found for {series_item.name}.")
                    return
                dlg = SeriesEpisodesDialog(self, series_item, groups)
                dlg.exec()
                self.set_status(f"Loaded episodes: {series_item.name}")

            QApplication.instance().postEvent(self, _CallEvent(show_dialog))

        threading.Thread(target=worker, daemon=True).start()

    def play_episode(self, series_item: MediaItem, episode: MediaItem, raw_episode=None, playlist=None, episode_index: int = -1):
        self.set_status(f"Resolving: {episode.episode_label or episode.name}...")

        def worker():
            url, subtitles = choose_episode_stream(episode, raw_episode)

            if not url:
                signals.status.emit(f"Failed to resolve: {episode.name}")
                return

            self._start_playback(
                episode.uid,
                episode.name,
                url,
                subtitles,
                episode.image_path or series_item.image_path,
                "episode",
                episode,
                series_item,
                playlist or [],
                episode_index,
            )

        threading.Thread(target=worker, daemon=True).start()

    def set_next_episode_from_playlist(self):
        self.next_episode_item = None
        self.next_episode_raw = None
        if self.current_episode_index < 0:
            return
        next_index = self.current_episode_index + 1
        if 0 <= next_index < len(self.current_episode_playlist):
            self.next_episode_item, self.next_episode_raw = self.current_episode_playlist[next_index]

    def play_next_episode(self):
        if not self.next_episode_item or not self.current_series_item:
            return
        next_index = self.current_episode_index + 1
        self.play_episode(
            self.current_series_item,
            self.next_episode_item,
            self.next_episode_raw,
            self.current_episode_playlist,
            next_index,
        )

    def _start_playback(
        self,
        uid: str,
        name: str,
        url: str,
        subtitles: Optional[List[SubtitleTrack]] = None,
        art_path: str = "",
        media_type: str = "",
        source_item: Optional[MediaItem] = None,
        series_item: Optional[MediaItem] = None,
        episode_playlist=None,
        episode_index: int = -1,
    ):
        def do_play():
            log(f"[PLAY] {name} -> {url}")
            subtitles_to_add = subtitles or []
            self.save_current_watch_progress(force=True)
            self.watch_progress_suppressed.discard(uid)

            self.current_uid = uid
            self.current_url = url
            self.current_name = name
            self.current_art_path = art_path
            self.current_media_type = media_type
            self.current_stream_id = source_item.stream_id if source_item else 0
            self.current_container_extension = source_item.container_extension if source_item else ""
            self.current_parent_uid = source_item.parent_uid if source_item else ""
            self.current_season_label = source_item.season_label if source_item else ""
            self.current_episode_label = source_item.episode_label if source_item else ""
            if media_type == "episode":
                self.current_series_item = series_item
                self.current_episode_playlist = episode_playlist or []
                self.current_episode_index = episode_index
                self.set_next_episode_from_playlist()
            else:
                self.current_series_item = None
                self.current_episode_playlist = []
                self.current_episode_index = -1
                self.next_episode_item = None
                self.next_episode_raw = None
            progress = self.watch_progress.get(uid, {}) if media_type in ("movie", "episode") else {}
            self.current_resume_target = float(progress.get("position") or 0)
            self.live_last_pos = 0
            self.live_last_progress_at = time.monotonic()
            self.live_reconnect_in_progress = False
            self.is_paused = False
            self.pause_btn.setText("Pause")
            self.subtitle_tracks = []
            self.syncing_subtitle_combo = True
            self.subtitle_combo.blockSignals(True)
            self.subtitle_combo.clear()
            self.subtitle_combo.addItem("Off", None)
            self.subtitle_combo.setCurrentIndex(0)
            self.subtitle_combo.blockSignals(False)
            self.syncing_subtitle_combo = False

            target_frame = self.fullscreen_window.video_frame if self.is_video_fullscreen and self.fullscreen_window else self.video_surface
            target_frame.update()
            hwnd = target_frame.winId()

            try:
                self.player.stop()
            except Exception:
                pass

            self.player.wid = int(hwnd)
            self.player.play(url)
            self.player.volume = self.volume_slider.value()
            self.player.mute = self.is_muted
            self.show_player_overlay()
            self.force_subtitles_off()

            for sub in subtitles_to_add:
                try:
                    self.player.sub_add(sub.url, "select", sub.name)
                    self.force_subtitles_off()
                    log(f"[SUBTITLE] Added {sub.name}: {sub.url}")
                except Exception as e:
                    log(f"[SUBTITLE ERROR] {sub.name}: {repr(e)}")

            QTimer.singleShot(500, self.force_subtitles_off)
            QTimer.singleShot(1200, self.refresh_subtitle_tracks)
            QTimer.singleShot(1500, self.force_subtitles_off)
            QTimer.singleShot(2500, self.refresh_subtitle_tracks)
            QTimer.singleShot(3000, self.force_subtitles_off)
            QTimer.singleShot(900, self.resume_current_after_load)
            QTimer.singleShot(1800, self.resume_current_after_load)

            if subtitles_to_add:
                self.set_status(f"Playing: {name} ({len(subtitles_to_add)} subtitle track(s), off by default)")
            else:
                self.set_status(f"Playing: {name}")

        QApplication.instance().postEvent(self, _CallEvent(do_play))


# ---------- MAIN THREAD CALLBACK EVENT ----------

class _CallEvent(QEvent):
    EVENT_TYPE = QEvent.Type(QEvent.registerEventType())

    def __init__(self, callback):
        super().__init__(self.EVENT_TYPE)
        self.callback = callback


_old_event = QWidget.event


def _new_event(self, e):
    if isinstance(e, _CallEvent):
        e.callback()
        return True
    return _old_event(self, e)


QWidget.event = _new_event


