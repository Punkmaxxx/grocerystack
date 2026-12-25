"""Expiration / spoilage dashboard cards for Spoilage Tracker (QPainter only).

Three compact local-only cards painted by hand (no QtCharts dependency):

  * **Next 7 days** — unit counts per day as a bar sparkline (expired bars are
    red, today/tomorrow/two-day bars orange/yellow, later bars green).  Clicking
    a bar emits ``day_clicked(iso_date)`` so the window can filter its list.
  * **Red flags** — count / units of large quantity items expiring in 3–4 days;
    clicking emits ``red_flag_clicked()``.
  * **Waste trend** — thrown-away units in the last 7 days compared to the
    previous 7 days, with an up/down arrow.

All data is computed locally from the spoilage store and passed in via
:meth:`set_data`; nothing here touches the network.
"""
from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from suiteqt import theme
from suiteqt.theme import PAL


class SpoilageDashboard(QWidget):
    """Compact painted dashboard strip (7-day bars + red flags + waste trend)."""

    day_clicked = Signal(str)
    red_flag_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("spoilDashboard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(104)
        self.setMaximumHeight(132)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.days: list[dict] = []
        self.red_flag_count = 0
        self.red_flag_units = 0
        self.waste_recent = 0
        self.waste_prior = 0
        self.red_flag_active = False
        self.day_filter: str | None = None
        self._bar_rects: list[tuple[QRect, str]] = []
        self._red_rect = QRect()
        self._hover_red = False

    # -- data -----------------------------------------------------------
    def set_data(self, data: dict | None) -> None:
        data = data or {}
        self.days = list(data.get("days") or [])
        self.red_flag_count = int(data.get("red_flag_count") or 0)
        self.red_flag_units = int(data.get("red_flag_units") or 0)
        self.waste_recent = int(data.get("waste_recent") or 0)
        self.waste_prior = int(data.get("waste_prior") or 0)
        self.red_flag_active = bool(data.get("red_flag_active", self.red_flag_active))
        self.day_filter = data.get("day_filter", self.day_filter)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(860, 112)

    def minimumSizeHint(self) -> QSize:
        return QSize(520, 104)

    # -- painting -------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        bg = QColor(PAL["card"])
        border = QColor(PAL["border"])
        painter.setPen(QPen(border, 1))
        painter.setBrush(bg)
        painter.drawRoundedRect(QRect(0, 0, w - 1, h - 1), 10, 10)

        pad = 10
        gap = 10
        waste_w = min(200, max(140, int(w * 0.22)))
        red_w = min(178, max(130, int(w * 0.20)))
        chart_w = max(140, w - (pad * 2) - gap * 2 - red_w - waste_w)
        x0 = pad
        chart_rect = QRect(x0, pad, chart_w, h - pad * 2)
        red_rect = QRect(chart_rect.right() + gap, pad, red_w, h - pad * 2)
        waste_rect = QRect(red_rect.right() + gap, pad, waste_w, h - pad * 2)
        self._red_rect = red_rect

        self._paint_chart(painter, chart_rect)
        self._paint_red_flags(painter, red_rect)
        self._paint_waste(painter, waste_rect)
        painter.end()

    def _caption_font(self):
        font = theme.ui_font(0.82)
        return font

    def _paint_chart(self, painter: QPainter, rect: QRect) -> None:
        painter.setPen(QColor(PAL["secondary"]))
        painter.setFont(self._caption_font())
        caption = "Next 7 days · units expiring"
        if self.day_filter:
            caption += f"  (filtered: {self.day_filter})"
        painter.drawText(QRect(rect.left(), rect.top(), rect.width(), 18),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         caption)
        chart_top = rect.top() + 22
        chart_bottom = rect.bottom() - 16
        chart_h = max(24, chart_bottom - chart_top)
        bars = self.days or []
        self._bar_rects = []
        if not bars:
            painter.setPen(QColor(PAL["secondary"]))
            painter.drawText(QRect(rect.left(), chart_top, rect.width(), chart_h),
                             int(Qt.AlignmentFlag.AlignCenter),
                             "No expiring stock in the next 7 days")
            return
        max_units = max([int(b.get("units") or 0) for b in bars] + [1])
        slot = rect.width() / max(1, len(bars))
        bar_w = max(8, int(slot * 0.58))
        painter.setFont(theme.ui_font(0.78))
        for idx, bar in enumerate(bars):
            units = int(bar.get("units") or 0)
            slot_x = rect.left() + int(idx * slot)
            bar_h = int((units / max_units) * (chart_h - 6)) if units > 0 else 2
            bar_rect = QRect(slot_x + (int(slot) - bar_w) // 2,
                             chart_bottom - bar_h, bar_w, max(1, bar_h))
            level = bar.get("level") or "ok"
            if level in ("expired", "today"):
                color = QColor(PAL["red"])
            elif level in ("tomorrow", "two_days"):
                color = QColor(PAL["orange"])
            else:
                color = QColor(PAL["green"])
            iso = str(bar.get("date") or "")
            selected = bool(self.day_filter and self.day_filter == iso)
            painter.setPen(QPen(QColor(PAL["accent"]) if selected else color,
                                2 if selected else 0))
            painter.setBrush(color if units > 0 else QColor(PAL["separator"]))
            painter.drawRoundedRect(bar_rect, 3, 3)
            self._bar_rects.append((bar_rect.adjusted(-3, -4, 3, 16), iso))
            painter.setPen(QColor(PAL["text"] if selected else PAL["secondary"]))
            count_txt = str(units)
            painter.drawText(
                QRect(slot_x, bar_rect.top() - 15, int(slot), 14),
                int(Qt.AlignmentFlag.AlignCenter), count_txt)
            painter.setPen(QColor(PAL["secondary"]))
            painter.drawText(
                QRect(slot_x, chart_bottom + 1, int(slot), 15),
                int(Qt.AlignmentFlag.AlignCenter), str(bar.get("label") or ""))

    def _paint_red_flags(self, painter: QPainter, rect: QRect) -> None:
        painter.setPen(QPen(QColor(PAL["red"]) if self.red_flag_active
                            else QColor(PAL["border"]), 2 if self.red_flag_active else 1))
        painter.setBrush(QColor(PAL["bg"]))
        painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), 8, 8)
        painter.setPen(QColor(PAL["secondary"]))
        painter.setFont(self._caption_font())
        painter.drawText(QRect(rect.left() + 10, rect.top() + 6, rect.width() - 20, 16),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         "Red flags (3–4 days)")
        painter.setPen(QColor(PAL["red"] if self.red_flag_count else PAL["green"]))
        value_font = theme.ui_font(1.35, weight=600)
        painter.setFont(value_font)
        painter.drawText(QRect(rect.left() + 10, rect.top() + 24, rect.width() - 20, 30),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         str(self.red_flag_count))
        painter.setPen(QColor(PAL["secondary"]))
        painter.setFont(self._caption_font())
        sub = (f"{self.red_flag_units} units flagged · click to filter"
               if self.red_flag_count else "none")
        painter.drawText(QRect(rect.left() + 10, rect.top() + 56,
                               rect.width() - 20, rect.height() - 60),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                             | Qt.TextFlag.TextWordWrap),
                         sub)

    def _paint_waste(self, painter: QPainter, rect: QRect) -> None:
        painter.setPen(QPen(QColor(PAL["border"]), 1))
        painter.setBrush(QColor(PAL["bg"]))
        painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), 8, 8)
        painter.setPen(QColor(PAL["secondary"]))
        painter.setFont(self._caption_font())
        painter.drawText(QRect(rect.left() + 10, rect.top() + 6, rect.width() - 20, 16),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         "Waste trend (7 days)")
        painter.setPen(QColor(PAL["text"]))
        painter.setFont(theme.ui_font(1.35, weight=600))
        painter.drawText(QRect(rect.left() + 10, rect.top() + 24, rect.width() - 20, 30),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         f"{self.waste_recent} units")
        delta = self.waste_recent - self.waste_prior
        if delta > 0:
            arrow, color = f"▲ +{delta} vs prior 7d", PAL["red"]
        elif delta < 0:
            arrow, color = f"▼ {delta} vs prior 7d", PAL["green"]
        else:
            arrow, color = "→ same as prior 7d", PAL["secondary"]
        painter.setPen(QColor(color))
        painter.setFont(self._caption_font())
        painter.drawText(QRect(rect.left() + 10, rect.top() + 56,
                               rect.width() - 20, rect.height() - 60),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                             | Qt.TextFlag.TextWordWrap),
                         arrow)

    # -- interaction ----------------------------------------------------
    def bar_at(self, pos: QPoint) -> str | None:
        for rect, iso in self._bar_rects:
            if rect.contains(pos):
                return iso
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            iso = self.bar_at(pos)
            if iso:
                self.day_clicked.emit(iso)
                return
            if not self._red_rect.isNull() and self._red_rect.contains(pos):
                self.red_flag_clicked.emit()
                return
        super().mousePressEvent(event)


def build_dashboard_data(rows: list[dict], store=None,
                         today: date | None = None,
                         red_flags: list[dict] | None = None,
                         day_filter: str | None = None,
                         red_flag_active: bool = False) -> dict:
    """Compute the 7-day forecast, red-flag totals and waste trend locally.

    ``rows`` are grouped listing rows (with expiration_date/days_until/level/
    remaining_quantity).  ``store`` (optional) supplies raw entries for the
    thrown-away trend using each entry's ``updated_at``/``recorded_at`` date.
    """
    today = today or date.today()
    day_map: dict[str, dict] = {}
    for offset in range(7):
        d = today.fromordinal(today.toordinal() + offset)
        iso = d.isoformat()
        label = "Today" if offset == 0 else d.strftime("%a")
        if offset == 0:
            level = "today"
        elif offset == 1:
            level = "tomorrow"
        elif offset == 2:
            level = "two_days"
        else:
            level = "upcoming"
        day_map[iso] = {"date": iso, "label": label, "units": 0, "level": level}
    for row in rows or []:
        iso = str(row.get("expiration_date") or "")
        if iso not in day_map:
            continue
        units = int(row.get("remaining_quantity", row.get("quantity") or 0) or 0)
        if units <= 0:
            continue
        day_map[iso]["units"] += units
        lvl = row.get("level")
        if lvl in ("today", "tomorrow", "two_days") and lvl != "ok":
            if lvl == "today" or day_map[iso]["level"] != "today":
                day_map[iso]["level"] = lvl
    flags = red_flags if red_flags is not None else []
    waste_recent = waste_prior = 0
    if store is not None:
        try:
            raw_rows = store.list_entries()
        except Exception:
            raw_rows = []
        for raw in raw_rows or []:
            thrown = int(raw.get("thrown_away") or 0)
            if thrown <= 0:
                continue
            stamp = str(raw.get("updated_at") or raw.get("recorded_at") or "")
            try:
                when_dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                # Timestamps are stored in UTC; compare against the local
                # calendar day so evening throw-aways count as today.
                when = (when_dt.astimezone().date()
                        if when_dt.tzinfo is not None else when_dt.date())
            except ValueError:
                try:
                    when = date.fromisoformat(stamp[:10])
                except ValueError:
                    continue
            days_ago = (today - when).days
            if 0 <= days_ago <= 6:
                waste_recent += thrown
            elif 7 <= days_ago <= 13:
                waste_prior += thrown
    return {
        "days": [day_map[today.fromordinal(today.toordinal() + o).isoformat()]
                 for o in range(7)],
        "red_flag_count": len(flags),
        "red_flag_units": sum(int(f.get("units") or 0) for f in flags),
        "waste_recent": waste_recent,
        "waste_prior": waste_prior,
        "day_filter": day_filter,
        "red_flag_active": red_flag_active,
    }


__all__ = ["SpoilageDashboard", "build_dashboard_data"]
