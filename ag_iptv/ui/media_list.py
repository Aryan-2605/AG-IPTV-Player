from typing import List, Optional

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QStyledItemDelegate, QStyle, QVBoxLayout

from ag_iptv.core import MediaItem, POSTER_PIXMAPS, SubtitleTrack, signals

# ---------- VIRTUAL LIST ----------

class MediaListModel(QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.items: List[MediaItem] = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.items):
            return None

        item = self.items[index.row()]
        if role == Qt.DisplayRole:
            return item.name
        if role == Qt.UserRole:
            return item
        if role == Qt.SizeHintRole:
            return QSize(320, 74)
        return None

    def set_items(self, items: List[MediaItem]):
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def item_at(self, row: int) -> Optional[MediaItem]:
        if 0 <= row < len(self.items):
            return self.items[row]
        return None

    def update_item(self, uid: str):
        for row, item in enumerate(self.items):
            if item.uid == uid:
                index = self.index(row, 0)
                self.dataChanged.emit(index, index, [Qt.DisplayRole])
                return


class MediaItemDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(option.rect.width(), 74)

    def paint(self, painter: QPainter, option, index):
        item = index.data(Qt.UserRole)
        if not item:
            return

        painter.save()
        rect = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)

        bg = QColor("#0f3d8c" if selected else "#111a2f" if hover else "#07111f")
        border = QColor("#73b7ff" if selected or hover else "#14294a")
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(border)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 8, 8)

        icon_rect = QRect(rect.left() + 10, rect.top() + 8, 76, rect.height() - 16)
        pixmap = POSTER_PIXMAPS.get(item.image_path)
        if pixmap and not pixmap.isNull():
            scale_mode = Qt.KeepAspectRatio if item.media_type == "live" else Qt.KeepAspectRatioByExpanding
            scaled = pixmap.scaled(icon_rect.size(), scale_mode, Qt.SmoothTransformation)
            x = icon_rect.left() - max(0, (scaled.width() - icon_rect.width()) // 2)
            y = icon_rect.top() - max(0, (scaled.height() - icon_rect.height()) // 2)
            if item.media_type == "live":
                x = icon_rect.left() + (icon_rect.width() - scaled.width()) // 2
                y = icon_rect.top() + (icon_rect.height() - scaled.height()) // 2
            painter.save()
            painter.setClipRect(icon_rect)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#061226"))
            painter.drawRoundedRect(icon_rect, 8, 8)
            painter.drawPixmap(x, y, scaled)
            painter.restore()
            painter.setPen(QColor("#2b72bd"))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(icon_rect, 8, 8)
        else:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#48a7ff"))
            painter.drawRoundedRect(icon_rect, 8, 8)
            painter.setPen(QColor("#061226"))
            play_font = QFont(option.font)
            play_font.setBold(True)
            painter.setFont(play_font)
            painter.drawText(icon_rect, Qt.AlignCenter, "Live" if item.media_type == "live" else "Play")

        type_map = {"live": "Live TV", "movie": "Movie", "series": "Series", "episode": "Episode"}
        category = f"{type_map.get(item.media_type, 'Item')} - {item.category_name or 'Uncategorised'}"

        if item.media_type == "movie":
            extra = f"Format: {(item.container_extension or 'VOD').upper()}"
        elif item.media_type == "episode":
            extra = item.episode_label or "Continue watching episode"
        elif item.media_type == "series":
            extra = "Open seasons and episodes"
        elif item.now_title or item.next_title:
            extra = f"Now: {item.now_title or 'Unknown'}"
            if item.next_title:
                extra += f" - Next: {item.next_title}"
        else:
            extra = "EPG loads when visible"

        text_left = icon_rect.right() + 14
        text_right = rect.right() - 12
        name_rect = QRect(text_left, rect.top() + 8, text_right - text_left, 20)
        cat_rect = QRect(text_left, rect.top() + 31, text_right - text_left, 16)
        extra_rect = QRect(text_left, rect.top() + 50, text_right - text_left, 16)

        name_font = QFont(option.font)
        name_font.setPointSize(9)
        name_font.setBold(True)
        painter.setFont(name_font)
        painter.setPen(QColor("#f4f8ff"))
        painter.drawText(name_rect, Qt.AlignLeft | Qt.AlignVCenter, painter.fontMetrics().elidedText(item.name, Qt.ElideRight, name_rect.width()))

        small_font = QFont(option.font)
        small_font.setPointSize(8)
        painter.setFont(small_font)
        painter.setPen(QColor("#b8c7dc"))
        painter.drawText(cat_rect, Qt.AlignLeft | Qt.AlignVCenter, painter.fontMetrics().elidedText(category, Qt.ElideRight, cat_rect.width()))
        painter.drawText(extra_rect, Qt.AlignLeft | Qt.AlignVCenter, painter.fontMetrics().elidedText(extra, Qt.ElideRight, extra_rect.width()))

        painter.restore()


# ---------- CARD ----------

class MediaCard(QFrame):
    clicked = Signal(str)

    def __init__(self, item: MediaItem):
        super().__init__()
        self.item = item
        self.setObjectName("ChannelCard")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(76)
        self._build_ui()

    def _build_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(12)

        icon = QFrame()
        icon.setFixedSize(QSize(42, 42))
        icon.setObjectName("ChannelIcon")
        layout.addWidget(icon)

        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)

        self.name_label = QLabel(self.item.name)
        self.name_label.setObjectName("ChannelName")
        self.name_label.setWordWrap(True)

        type_map = {
            "live": "Live TV",
            "movie": "Movie",
            "series": "Series"
        }

        self.category_label = QLabel(
            f"{type_map.get(self.item.media_type)} • {self.item.category_name or 'Uncategorised'}"
        )
        self.category_label.setObjectName("ChannelCategory")

        self.extra_label = QLabel(self._format_extra())
        self.extra_label.setObjectName("ChannelEPG")
        self.extra_label.setWordWrap(True)

        text_layout.addWidget(self.name_label)
        text_layout.addWidget(self.category_label)
        text_layout.addWidget(self.extra_label)
        layout.addLayout(text_layout)

        play_btn = QLabel("▶")
        play_btn.setObjectName("PlayPill")
        play_btn.setAlignment(Qt.AlignCenter)
        play_btn.setFixedSize(QSize(32, 32))
        layout.addWidget(play_btn)

    def _format_extra(self):
        if self.item.media_type == "movie":
            return f"Format: {(self.item.container_extension or 'VOD').upper()}"

        if self.item.media_type == "episode":
            return self.item.episode_label or "Continue watching episode"

        if self.item.media_type == "series":
            return "Open seasons and episodes"

        if self.item.now_title or self.item.next_title:
            now_txt = self.item.now_title or "Unknown"
            next_txt = self.item.next_title or ""
            return f"Now: {now_txt}" + (f" • Next: {next_txt}" if next_txt else "")

        return "EPG: loading..."

    def update_epg(self, now_title: str, next_title: str):
        self.item.now_title = now_title
        self.item.next_title = next_title
        self.extra_label.setText(self._format_extra())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.item.uid)
        super().mouseReleaseEvent(event)

