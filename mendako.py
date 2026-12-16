#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
めんだこ水槽 — Windows用 作業サポートアプリ

画面右下に常駐する小さな水槽ウィジェット（めんだこ＋現在時刻＋ポモドーロタイマー）と、
ToDo・予定表・タイマー設定・メモを扱うメインアプリのセット。

使い方:
    pip install PySide6
    python mendako.py

データは %APPDATA%\\Mendako\\data.json に自動保存されます。
--portable を付けると、スクリプト／exe と同じフォルダに保存します。
mendako.png をスクリプト／exe と同じフォルダに置くと、
コード描画のめんだこの代わりにその画像を使います（透過PNG推奨）。
"""

from __future__ import annotations

import json
import math
import os
import random
import sys
import threading
import time
import uuid
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path

APP_NAME = "めんだこ水槽"
APP_ID = "Mendako"

# ---------------------------------------------------------------------------
# 純粋ロジック（Qtなしでテストできる部分）
# ---------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    "work_min": 25,
    "break_min": 5,
    "long_break_min": 15,
    "cycles_before_long_break": 4,
    "use_long_break": False,
    "sound": True,
    "auto_start_next": True,
    "always_on_top": True,
    "tank_scale": 1.0,
    "tank_opacity": 0.97,
    "notify_min_before": 10,
}

DEFAULT_DATA = {
    "version": 1,
    "settings": deepcopy(DEFAULT_SETTINGS),
    "todos": [],
    "events": [],
    "memo": "",
    "timer": {"phase": "work", "remaining_sec": 25 * 60, "running": False,
              "completed_work": 0},
    "stats": {"date": "", "completed_today": 0, "total_completed": 0},
    "notified": [],          # 通知済みの予定キー（"日付:id"）
    "tank_pos": None,        # [x, y] 前回の水槽位置
}


def format_mmss(total_sec: float) -> str:
    total = max(0, int(math.ceil(total_sec)))
    return f"{total // 60:02d}:{total % 60:02d}"


def phase_duration_sec(phase: str, settings: dict) -> int:
    if phase == "work":
        return int(settings["work_min"]) * 60
    if phase == "long_break":
        return int(settings["long_break_min"]) * 60
    return int(settings["break_min"]) * 60


def next_phase(current: str, completed_work: int, settings: dict) -> tuple[str, int]:
    """フェーズ終了時の次フェーズと、更新後の完了作業回数を返す。"""
    if current == "work":
        completed_work += 1
        every = max(1, int(settings.get("cycles_before_long_break", 4)))
        if settings.get("use_long_break") and completed_work % every == 0:
            return "long_break", completed_work
        return "break", completed_work
    return "work", completed_work


def phase_label(phase: str) -> str:
    return {"work": "作業", "break": "休憩", "long_break": "長めの休憩"}.get(phase, phase)


def app_base_dir() -> Path:
    """スクリプト／exe のあるフォルダ。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def data_dir(portable: bool = False) -> Path:
    override = os.environ.get("MENDATA_DIR")
    if override:
        return Path(override)
    if portable:
        return app_base_dir()
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_ID
    return Path.home() / f".{APP_ID.lower()}"


def normalize_data(raw) -> dict:
    data = deepcopy(DEFAULT_DATA)
    if not isinstance(raw, dict):
        return data
    for key in ("todos", "events", "notified"):
        if isinstance(raw.get(key), list):
            data[key] = raw[key]
    if isinstance(raw.get("memo"), str):
        data["memo"] = raw["memo"]
    if isinstance(raw.get("settings"), dict):
        for k, v in raw["settings"].items():
            if k in DEFAULT_SETTINGS:
                data["settings"][k] = v
    if isinstance(raw.get("timer"), dict):
        data["timer"].update({k: v for k, v in raw["timer"].items()
                              if k in DEFAULT_DATA["timer"]})
    if data["timer"].get("phase") not in ("work", "break", "long_break"):
        data["timer"]["phase"] = "work"
    if isinstance(raw.get("stats"), dict):
        data["stats"].update({k: v for k, v in raw["stats"].items()
                              if k in DEFAULT_DATA["stats"]})
    if isinstance(raw.get("tank_pos"), list) and len(raw["tank_pos"]) == 2:
        data["tank_pos"] = raw["tank_pos"]
    # id の無い古い項目に id を振る
    for item in data["todos"] + data["events"]:
        if isinstance(item, dict) and not item.get("id"):
            item["id"] = uuid.uuid4().hex
    return data


def load_data(path: Path) -> dict:
    try:
        return normalize_data(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return deepcopy(DEFAULT_DATA)
    except Exception:
        # 壊れていたら退避して初期データで起動する（黙って消さない）
        try:
            path.rename(path.with_suffix(f".broken-{datetime.now():%Y%m%d%H%M%S}.json"))
        except Exception:
            pass
        return deepcopy(DEFAULT_DATA)


def save_data(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def sort_todos(todos: list) -> list:
    def key(t):
        due = t.get("due") or "9999-12-31"
        return (bool(t.get("done")), -int(t.get("priority", 1)), due,
                t.get("created", ""))
    return sorted(todos, key=key)


def run_self_test() -> int:
    assert format_mmss(0) == "00:00"
    assert format_mmss(61) == "01:01"
    assert format_mmss(25 * 60) == "25:00"
    s = deepcopy(DEFAULT_SETTINGS)
    assert phase_duration_sec("work", s) == 1500
    assert next_phase("work", 0, s) == ("break", 1)
    assert next_phase("break", 1, s) == ("work", 1)
    s["use_long_break"] = True
    assert next_phase("work", 3, s) == ("long_break", 4)
    d = normalize_data({"settings": {"work_min": 50, "bogus": 1},
                        "todos": [{"title": "x"}]})
    assert d["settings"]["work_min"] == 50 and "bogus" not in d["settings"]
    assert d["todos"][0]["id"]
    todos = [{"title": "b", "done": True, "priority": 2},
             {"title": "a", "done": False, "priority": 0, "due": "2026-01-01"},
             {"title": "c", "done": False, "priority": 2}]
    assert [t["title"] for t in sort_todos(todos)] == ["c", "a", "b"]
    print("self-test OK")
    return 0


if "--self-test" in sys.argv:
    raise SystemExit(run_self_test())

# ---------------------------------------------------------------------------
# Qt 本体
# ---------------------------------------------------------------------------

try:
    from PySide6.QtCore import (QDate, QLockFile, QObject, QPoint, QPointF,
                                QRectF, Qt, QTime, QTimer, Signal)
    from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QGuiApplication,
                               QIcon, QLinearGradient, QPainter, QPainterPath,
                               QPen, QPixmap, QPolygonF, QTextCharFormat)
    from PySide6.QtWidgets import (QApplication, QCalendarWidget, QCheckBox,
                                   QComboBox, QDateEdit, QDialog,
                                   QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                                   QHBoxLayout, QLabel, QLineEdit, QListWidget,
                                   QListWidgetItem, QMainWindow, QMenu,
                                   QMessageBox, QPushButton, QSlider, QSpinBox,
                                   QTabWidget, QTextEdit, QTimeEdit, QVBoxLayout,
                                   QWidget, QSystemTrayIcon)
except ImportError:
    print("PySide6 が必要です。  pip install PySide6  を実行してください。")
    raise SystemExit(1)


class Store:
    def __init__(self, portable: bool = False):
        self.dir = data_dir(portable)
        self.path = self.dir / "data.json"
        self.data = load_data(self.path)

    @property
    def settings(self) -> dict:
        return self.data["settings"]

    def save(self) -> None:
        try:
            save_data(self.path, self.data)
        except Exception as e:  # 保存失敗でアプリを落とさない
            print(f"保存に失敗しました: {e}", file=sys.stderr)


def play_chime(kind: str) -> None:
    """作業終了／休憩終了のチャイム。Windowsでは winsound、それ以外は beep。"""
    notes = [(880, 180), (1175, 260)] if kind == "work_done" else [(1175, 180), (880, 300)]
    if sys.platform.startswith("win"):
        def _play():
            try:
                import winsound
                for freq, ms in notes:
                    winsound.Beep(freq, ms)
            except Exception:
                pass
        threading.Thread(target=_play, daemon=True).start()
    else:
        QApplication.beep()


def set_windows_startup(enabled: bool) -> bool:
    """Windowsのスタートアップ登録（HKCU Runキー）。"""
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg
        if getattr(sys, "frozen", False):
            cmd = f'"{sys.executable}"'
        else:
            cmd = f'"{sys.executable}" "{Path(__file__).resolve()}"'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_ID, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_ID)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def windows_startup_enabled() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
            winreg.QueryValueEx(key, APP_ID)
            return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# ミニ水槽
# ---------------------------------------------------------------------------

class MendakoTank(QWidget):
    """右下に常駐する、枠なし・半透明・最前面の小さな水槽。"""

    BASE_W, BASE_H = 250, 200

    toggle_requested = Signal()
    reset_requested = Signal()
    main_requested = Signal()
    quit_requested = Signal()
    moved = Signal(int, int)

    def __init__(self, store: Store):
        super().__init__()
        self.store = store
        self.phase = "work"
        self.remaining = 25 * 60.0
        self.total = 25 * 60.0
        self.running = False

        # めんだこの位置（250x200 の座標系）と泳ぎの状態
        self.mx, self.my = 125.0, 105.0
        self.tx, self.ty = self.mx, self.my
        self.wait_until = 0.0
        self.facing = 1
        self.mode = "swim"        # swim/dash/loop/zigzag/spin/rest
        self.mode_until = 0.0
        self.spin_angle = 0.0
        self.loop_cx, self.loop_cy, self.loop_r, self.loop_a = 125.0, 100.0, 34.0, 0.0
        self.t0 = time.monotonic()
        self.bubbles = [self._new_bubble(random.uniform(0, 170)) for _ in range(14)]
        self.message = ""
        self.message_until = 0.0
        self._drag_offset: QPoint | None = None
        self._custom_image = self._load_custom_image()

        self.setWindowTitle(APP_NAME)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.apply_window_flags()
        self.apply_size()
        self.setToolTip("ダブルクリック: 開始/一時停止\nドラッグ: 移動\n右クリック: メニュー")

        self.anim = QTimer(self)
        self.anim.timeout.connect(self._tick_anim)
        self.anim.start(40)

    # -- 設定反映 -----------------------------------------------------------
    def _load_custom_image(self):
        folders = [app_base_dir(), self.store.dir]
        meipass = getattr(sys, "_MEIPASS", None)  # PyInstaller同梱分
        if meipass:
            folders.append(Path(meipass))
        for folder in folders:
            p = folder / "mendako.png"
            if p.exists():
                pm = QPixmap(str(p))
                if not pm.isNull():
                    return pm
        # 同梱の埋め込み画像（mendako_image.py）
        try:
            import base64
            from mendako_image import MENDADO_PNG_BASE64
            pm = QPixmap()
            if pm.loadFromData(base64.b64decode(MENDADO_PNG_BASE64)):
                return pm
        except Exception:
            pass
        return None

    def apply_window_flags(self):
        flags = (Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.Tool)  # Tool = タスクバーに出さない
        if self.store.settings.get("always_on_top", True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        pos = self.pos()
        self.setWindowFlags(flags)
        self.move(pos)
        self.setWindowOpacity(float(self.store.settings.get("tank_opacity", 0.97)))
        if self.isVisible():
            self.show()

    def apply_size(self):
        scale = float(self.store.settings.get("tank_scale", 1.0))
        self.resize(int(self.BASE_W * scale), int(self.BASE_H * scale))

    def place_bottom_right(self):
        saved = self.store.data.get("tank_pos")
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        if saved:
            x = min(max(int(saved[0]), area.left()), area.right() - self.width())
            y = min(max(int(saved[1]), area.top()), area.bottom() - self.height())
            self.move(x, y)
        else:
            self.move(area.right() - self.width() - 16,
                      area.bottom() - self.height() - 16)

    def set_timer_state(self, phase, remaining, total, running):
        self.phase, self.remaining, self.total, self.running = \
            phase, remaining, max(total, 1), running

    def show_message(self, text: str, seconds: float = 6.0):
        self.message = text
        self.message_until = time.monotonic() + seconds
        self.update()

    # -- アニメーション -----------------------------------------------------
    def _new_bubble(self, y=None):
        return {"x": random.uniform(18, 232),
                "y": 185.0 if y is None else y,
                "r": random.uniform(1.6, 4.2),
                "speed": random.uniform(7, 16),
                "wobble": random.uniform(0, math.tau)}

    def _tick_anim(self):
        now = time.monotonic()
        dt = min(0.1, now - getattr(self, "_last_tick", now))
        self._last_tick = now

        # 泡（停止中はゆっくり）
        speed_factor = 1.0 if self.running else 0.35
        for i, b in enumerate(self.bubbles):
            b["y"] -= b["speed"] * speed_factor * dt
            if b["y"] < 34:
                self.bubbles[i] = self._new_bubble()

        # めんだこ：タイマー動作中だけ、水槽いっぱいにいろんな動きで泳ぐ
        if self.running:
            if now >= self.mode_until:
                self._choose_mode(now)
            if self.mode == "loop":
                self.loop_a += dt * (2.6 if self.phase == "work" else 1.7)
                nx = self.loop_cx + math.cos(self.loop_a) * self.loop_r
                ny = self.loop_cy + math.sin(self.loop_a) * self.loop_r * 0.62
                if abs(nx - self.mx) > 0.4:
                    self.facing = 1 if nx > self.mx else -1
                self.mx, self.my = nx, ny
            elif self.mode == "rest":
                pass  # ぷかぷか浮かんでひと休み（上下動は描画側）
            else:
                dx, dy = self.tx - self.mx, self.ty - self.my
                dist = math.hypot(dx, dy)
                if dist < 5:
                    self.mode_until = 0.0  # 着いたら次の動きへ
                else:
                    base = 58.0 if self.mode == "dash" else 38.0
                    if self.phase != "work":
                        base *= 0.65
                    speed = min(base, 13.0 + dist * 0.75)
                    step = min(dist, speed * dt)
                    self.mx += dx / dist * step
                    self.my += dy / dist * step
                    if self.mode == "zigzag":
                        # 進行方向と直角に大きくゆれて、ジグザグ泳ぐ
                        sway = math.sin(now * 6.5) * 34 * dt
                        self.mx += -dy / dist * sway
                        self.my += dx / dist * sway
                    if abs(dx) > 4:
                        self.facing = 1 if dx > 0 else -1
            if self.mode == "spin":
                self.spin_angle = (self.spin_angle + dt * 330) % 360
            elif self.spin_angle:
                # くるんと回り切ってから戻す
                self.spin_angle = (self.spin_angle + dt * 330) % 360
                if self.spin_angle < dt * 330:
                    self.spin_angle = 0.0
            self.mx = min(max(self.mx, 58), 192)
            self.my = min(max(self.my, 66), 134)
        else:
            # 停止中も、ゆっくり水槽の中を漂う
            dx, dy = self.tx - self.mx, self.ty - self.my
            dist = math.hypot(dx, dy)
            if dist < 5 or now >= self.mode_until:
                self.tx = random.uniform(64, 186)
                self.ty = random.uniform(70, 130)
                self.mode_until = now + random.uniform(5.0, 9.0)
            else:
                step = min(dist, 9.0 * dt)
                self.mx += dx / dist * step
                self.my += dy / dist * step
        self.update()

    def _choose_mode(self, now):
        # 同じ動きが続かないよう、重み付きでランダムに選ぶ
        modes = ["swim", "swim", "dash", "loop", "zigzag", "spin", "rest"]
        self.mode = random.choice(modes)
        self.tx = random.uniform(60, 190)
        self.ty = random.uniform(68, 132)
        if self.mode == "loop":
            self.loop_cx = random.uniform(88, 162)
            self.loop_cy = random.uniform(84, 118)
            self.loop_r = random.uniform(26, 44)
            self.loop_a = math.atan2(self.my - self.loop_cy,
                                     (self.mx - self.loop_cx) or 1)
            self.mode_until = now + random.uniform(2.6, 4.2)
        elif self.mode == "dash":
            self.mode_until = now + random.uniform(1.2, 2.2)
        elif self.mode == "spin":
            self.mode_until = now + random.uniform(1.1, 1.6)
        elif self.mode == "rest":
            self.mode_until = now + random.uniform(1.0, 2.0)
        else:
            self.mode_until = now + random.uniform(2.2, 4.0)

    # -- 操作 ---------------------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self.moved.emit(self.x(), self.y())

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            self.toggle_requested.emit()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        act_toggle = QAction("一時停止" if self.running else "開始", self)
        act_toggle.triggered.connect(self.toggle_requested.emit)
        act_reset = QAction("リセット", self)
        act_reset.triggered.connect(self.reset_requested.emit)
        act_main = QAction("メインアプリを開く", self)
        act_main.triggered.connect(self.main_requested.emit)
        act_home = QAction("右下に戻す", self)
        act_home.triggered.connect(self._go_home)
        act_quit = QAction("終了", self)
        act_quit.triggered.connect(self.quit_requested.emit)
        menu.addActions([act_toggle, act_reset])
        menu.addSeparator()
        menu.addActions([act_main, act_home])
        menu.addSeparator()
        menu.addAction(act_quit)
        menu.exec(event.globalPos())

    def _go_home(self):
        self.store.data["tank_pos"] = None
        self.place_bottom_right()
        self.moved.emit(self.x(), self.y())

    # -- 描画 ---------------------------------------------------------------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(self.width() / self.BASE_W, self.height() / self.BASE_H)
        now = time.monotonic()
        t = now - self.t0

        tank = QRectF(4, 4, 242, 192)
        # 水
        water = QLinearGradient(0, 4, 0, 196)
        water.setColorAt(0.0, QColor(238, 250, 255, 218))
        water.setColorAt(0.5, QColor(203, 237, 250, 198))
        water.setColorAt(1.0, QColor(164, 219, 241, 214))
        path = QPainterPath()
        path.addRoundedRect(tank, 22, 22)
        p.fillPath(path, QBrush(water))
        p.save()
        p.setClipPath(path)

        # 水面のゆらぎ
        p.setPen(QPen(QColor(255, 255, 255, 150), 2))
        wave = QPainterPath()
        for x in range(4, 247, 6):
            y = 30 + math.sin(t * 1.4 + x * 0.07) * 1.6
            wave.lineTo(x, y) if x > 4 else wave.moveTo(x, y)
        p.drawPath(wave)

        # 砂・小石
        sand = QPainterPath()
        sand.moveTo(0, 200)
        sand.lineTo(0, 172)
        sand.cubicTo(60, 160, 120, 178, 180, 168)
        sand.cubicTo(215, 162, 240, 168, 250, 174)
        sand.lineTo(250, 200)
        sand.closeSubpath()
        p.fillPath(sand, QColor(250, 240, 218, 232))
        for x, y, r in [(38, 184, 4), (96, 189, 3), (168, 185, 4.5), (214, 188, 3)]:
            p.setBrush(QColor(214, 196, 160, 200))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, y), r, r * 0.6)

        # 斜めに差し込む光と、ぼんやり浮かぶ光の丸
        for x0, width, alpha in [(36, 34, 34), (96, 20, 26), (168, 44, 30)]:
            ray = QPainterPath()
            ray.moveTo(x0, 4)
            ray.lineTo(x0 + width, 4)
            ray.lineTo(x0 + width - 42, 196)
            ray.lineTo(x0 - 42, 196)
            ray.closeSubpath()
            p.fillPath(ray, QColor(255, 255, 255, alpha))
        for x, y, r, alpha in [(42, 62, 17, 42), (208, 52, 13, 38),
                               (188, 118, 20, 30), (58, 128, 11, 34)]:
            p.setBrush(QColor(255, 255, 255, alpha))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, y), r, r)

        self._draw_seaweed(p, t)
        self._draw_shells(p)

        # 泡
        for b in self.bubbles:
            x = b["x"] + math.sin(t * 2 + b["wobble"]) * 2
            p.setBrush(QColor(255, 255, 255, 60))
            p.setPen(QPen(QColor(255, 255, 255, 185), 1))
            p.drawEllipse(QPointF(x, b["y"]), b["r"], b["r"])
            p.setBrush(QColor(255, 255, 255, 220))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x - b["r"] * 0.35, b["y"] - b["r"] * 0.35),
                          max(0.7, b["r"] * 0.28), max(0.7, b["r"] * 0.28))

        # めんだこの影と本体
        bob = math.sin(t * 1.65) * 4.6 if self.running else math.sin(t * 0.85) * 1.8
        p.setBrush(QColor(70, 130, 160, 60))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(self.mx, 182), 24, 5)
        if self._custom_image is not None:
            self._draw_custom(p, bob)
        else:
            self._draw_mendako(p, self.mx, self.my + bob, t)

        p.restore()

        # ガラスのふちとつや
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 215), 2.5))
        p.drawRoundedRect(tank, 22, 22)
        p.setPen(QPen(QColor(120, 190, 220, 120), 1))
        p.drawRoundedRect(tank.adjusted(3, 3, -3, -3), 19, 19)
        gloss = QPainterPath()
        gloss.moveTo(28, 14)
        gloss.cubicTo(60, 8, 110, 8, 150, 12)
        gloss.cubicTo(105, 20, 58, 22, 30, 26)
        gloss.closeSubpath()
        p.fillPath(gloss, QColor(255, 255, 255, 70))

        self._draw_labels(p, now)
        p.end()

    def _draw_seaweed(self, p, t):
        for base_x, height, phase, color in [
                (24, 62, 0.0, QColor(126, 205, 168, 185)),
                (36, 44, 1.3, QColor(150, 220, 184, 175)),
                (222, 56, 2.1, QColor(126, 205, 168, 185)),
                (210, 38, 0.7, QColor(168, 228, 196, 170))]:
            sway = math.sin(t * 1.1 + phase) * 5
            blade = QPainterPath()
            blade.moveTo(base_x - 4, 186)
            blade.cubicTo(base_x - 6, 186 - height * 0.5,
                          base_x + sway - 3, 186 - height * 0.8,
                          base_x + sway, 186 - height)
            blade.cubicTo(base_x + sway + 5, 186 - height * 0.75,
                          base_x + 6, 186 - height * 0.45,
                          base_x + 4, 186)
            blade.closeSubpath()
            p.fillPath(blade, color)
        # サンゴ
        p.setPen(QPen(QColor(255, 175, 182, 205), 5, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        for x1, y1, x2, y2 in [(196, 186, 192, 168), (196, 178, 184, 170),
                               (196, 176, 206, 166)]:
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def _draw_shells(self, p):
        # 貝がら
        for cx, cy, color in [(64, 184, QColor(255, 205, 190, 230)),
                              (150, 188, QColor(255, 225, 200, 230))]:
            p.setBrush(color)
            p.setPen(QPen(QColor(220, 160, 140, 200), 1))
            shell = QPainterPath()
            shell.moveTo(cx - 9, cy + 4)
            shell.cubicTo(cx - 10, cy - 8, cx + 10, cy - 8, cx + 9, cy + 4)
            shell.cubicTo(cx + 4, cy + 7, cx - 4, cy + 7, cx - 9, cy + 4)
            p.drawPath(shell)
            for dx in (-5, 0, 5):
                p.drawLine(QPointF(cx + dx, cy + 4), QPointF(cx + dx * 1.4, cy - 5))
        # ヒトデ
        p.setBrush(QColor(255, 178, 120, 230))
        p.setPen(Qt.PenStyle.NoPen)
        star = QPolygonF()
        for i in range(10):
            r = 8 if i % 2 == 0 else 3.6
            a = -math.pi / 2 + i * math.pi / 5
            star.append(QPointF(116 + r * math.cos(a), 186 + r * math.sin(a) * 0.8))
        p.drawPolygon(star)

    def _draw_custom(self, p, bob):
        pm = self._custom_image
        w = 112
        h = w * pm.height() / max(1, pm.width())
        t = time.monotonic() - self.t0
        p.save()
        p.translate(self.mx, self.my + bob)
        # ゆらゆら傾いて、もちもち伸び縮みする
        tilt = math.sin(t * 1.15) * (3.2 if self.running else 1.2)
        p.rotate(tilt * self.facing + self.spin_angle)
        squash = math.sin(t * 2.3) * (0.028 if self.running else 0.012)
        p.scale(1 + squash, 1 - squash)
        p.drawPixmap(QRectF(-w / 2, -h / 2, w, h), pm, QRectF(pm.rect()))
        p.restore()
        self._draw_state_marks(p, t, bob)

    def _draw_state_marks(self, p, t, bob):
        """休憩中はハート、停止中は zzz をそっと出す。"""
        if self.running and self.phase != "work":
            for i in range(3):
                cycle = (t * 0.35 + i / 3) % 1.0
                x = self.mx + 34 + math.sin(t * 2 + i * 2.1) * 4
                y = self.my + bob - 18 - cycle * 30
                alpha = int(200 * (1 - cycle))
                size = 4.5 + cycle * 2
                heart = QPainterPath()
                heart.moveTo(x, y + size * 0.9)
                heart.cubicTo(x - size * 1.3, y, x - size * 0.7, y - size,
                              x, y - size * 0.35)
                heart.cubicTo(x + size * 0.7, y - size, x + size * 1.3, y,
                              x, y + size * 0.9)
                p.fillPath(heart, QColor(255, 140, 160, alpha))
        elif not self.running:
            for i in range(3):
                cycle = (t * 0.3 + i / 3) % 1.0
                font = QFont("Yu Gothic UI", int(9 + cycle * 5))
                font.setBold(True)
                p.setFont(font)
                p.setPen(QColor(110, 160, 190, int(190 * (1 - cycle))))
                p.drawText(QPointF(self.mx + 38 + cycle * 10,
                                   self.my + bob - 22 - cycle * 22), "z")

    def _draw_mendako(self, p, cx, cy, t):
        """コード描画のめんだこ（あとで mendako.png に差し替え可能）。"""
        p.save()
        p.translate(cx, cy)
        p.scale(self.facing, 1)
        squash = 1 + math.sin(t * 3.2) * 0.03 if self.running else 1.0
        p.scale(1 / squash, squash)

        # ひらひらのスカート／触手
        for i, dx in enumerate((-20, -10, 0, 10, 20)):
            flutter = math.sin(t * 4 + i * 1.1) * (3 if self.running else 1)
            ribbon = QPainterPath()
            ribbon.moveTo(dx - 5, 12)
            ribbon.cubicTo(dx - 7, 24, dx + flutter - 4, 30, dx + flutter, 36)
            ribbon.cubicTo(dx + flutter + 5, 30, dx + 7, 23, dx + 5, 12)
            ribbon.closeSubpath()
            p.fillPath(ribbon, QColor(255, 170, 150, 205))

        # 耳のようなヒレ
        for side in (-1, 1):
            flap = math.sin(t * 5 + (0 if side < 0 else 1.5)) * (4 if self.running else 1)
            fin = QPainterPath()
            fin.moveTo(side * 24, -14)
            fin.cubicTo(side * 38, -22 + flap, side * 40, -6 + flap, side * 27, -2)
            fin.cubicTo(side * 24, -6, side * 23, -10, side * 24, -14)
            grad = QLinearGradient(side * 24, -20, side * 40, 0)
            grad.setColorAt(0, QColor(255, 190, 170, 235))
            grad.setColorAt(1, QColor(255, 140, 125, 235))
            p.fillPath(fin, QBrush(grad))

        # 傘（体）：すその波打つドーム
        body = QPainterPath()
        body.moveTo(-29, 14)
        body.cubicTo(-31, -12, -18, -30, 0, -31)
        body.cubicTo(18, -30, 31, -12, 29, 14)
        for i in range(6):  # すそのフリル
            x0 = 29 - i * (58 / 6)
            body.cubicTo(x0 - 3, 20, x0 - 6.5, 20, x0 - 58 / 6, 14)
        body.closeSubpath()
        grad = QLinearGradient(0, -32, 0, 20)
        grad.setColorAt(0, QColor(255, 219, 205, 248))
        grad.setColorAt(0.55, QColor(255, 176, 154, 248))
        grad.setColorAt(1, QColor(255, 143, 126, 248))
        p.fillPath(body, QBrush(grad))
        p.setPen(QPen(QColor(226, 110, 96, 160), 1.2))
        p.drawPath(body)

        # 模様とつや
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, r in [(-15, -18, 3.4), (12, -23, 2.6), (19, -9, 2.2)]:
            p.setBrush(QColor(255, 240, 230, 130))
            p.drawEllipse(QPointF(x, y), r, r * 0.75)
        p.setBrush(QColor(255, 255, 255, 110))
        p.drawEllipse(QPointF(-11, -20), 8, 4.5)

        # 顔
        on_break = self.phase != "work"
        if on_break and self.running:
            # 休憩中：にっこり閉じ目
            p.setPen(QPen(QColor(90, 50, 48), 2.2, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap))
            for ex in (-11, 11):
                eye = QPainterPath()
                eye.moveTo(ex - 4.5, -3)
                eye.cubicTo(ex - 2, -7, ex + 2, -7, ex + 4.5, -3)
                p.drawPath(eye)
            mouth = QPainterPath()
            mouth.moveTo(-3.5, 4)
            mouth.cubicTo(-1, 7.5, 1, 7.5, 3.5, 4)
            p.drawPath(mouth)
        elif not self.running:
            # 停止中：じっと（半目）
            p.setPen(QPen(QColor(90, 50, 48), 2.2, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap))
            for ex in (-11, 11):
                p.drawLine(QPointF(ex - 4, -3), QPointF(ex + 4, -3))
            p.drawEllipse(QPointF(0, 5), 1.8, 2.2)
        else:
            # 作業中：ぱっちり目
            for ex in (-11, 11):
                p.setBrush(QColor(70, 42, 44))
                p.drawEllipse(QPointF(ex, -3), 3.4, 4.2)
                p.setBrush(QColor(255, 255, 255, 235))
                p.drawEllipse(QPointF(ex - 1.1, -4.6), 1.2, 1.5)
            p.setPen(QPen(QColor(150, 80, 74), 1.8, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap))
            mouth = QPainterPath()
            mouth.moveTo(-3, 4.5)
            mouth.cubicTo(-1, 6.8, 1, 6.8, 3, 4.5)
            p.drawPath(mouth)
        # ほっぺ
        for bx in (-19, 19):
            p.setBrush(QColor(255, 120, 130, 110))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(bx, 3), 5.5, 3.4)
        p.restore()

    def _pill(self, p, rect, text, font_size, bold=False):
        p.setBrush(QColor(255, 255, 255, 205))
        p.setPen(QPen(QColor(255, 255, 255, 230), 1))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        font = QFont("Yu Gothic UI", font_size)
        font.setBold(bold)
        p.setFont(font)
        p.setPen(QColor(46, 92, 112))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_labels(self, p, now):
        clock = datetime.now().strftime("%H:%M")
        self._pill(p, QRectF(88, 9, 74, 24), clock, 13, bold=True)

        label = f"{phase_label(self.phase)} {format_mmss(self.remaining)}"
        if not self.running:
            label += " ⏸"
        self._pill(p, QRectF(62, 164, 126, 25), label, 12, bold=True)

        # 進捗バー
        ratio = 1 - self.remaining / self.total if self.total else 0
        bar = QRectF(70, 192, 110, 4)
        p.setBrush(QColor(255, 255, 255, 130))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(bar, 2, 2)
        if ratio > 0:
            color = QColor(255, 150, 130, 235) if self.phase == "work" \
                else QColor(110, 205, 170, 235)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(bar.x(), bar.y(), bar.width() * ratio, 4), 2, 2)

        # お知らせ吹き出し
        if self.message and now < self.message_until:
            font = QFont("Yu Gothic UI", 10)
            font.setBold(True)
            p.setFont(font)
            metrics = p.fontMetrics()
            w = min(226, metrics.horizontalAdvance(self.message) + 24)
            rect = QRectF((250 - w) / 2, 38, w, 26)
            p.setBrush(QColor(255, 255, 255, 238))
            p.setPen(QPen(QColor(255, 170, 150, 255), 1.5))
            p.drawRoundedRect(rect, 13, 13)
            p.setPen(QColor(90, 60, 58))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.message)


# ---------------------------------------------------------------------------
# メインアプリ
# ---------------------------------------------------------------------------

PRIORITY_LABELS = ["低", "中", "高"]

STYLE = """
QMainWindow, QDialog { background: #eef7fa; }
QTabWidget::pane { border: 1px solid #c4dde6; border-radius: 8px; background: white; }
QTabBar::tab { background: #dceef4; padding: 7px 18px; border-radius: 6px 6px 0 0;
               margin-right: 3px; color: #2e5c70; }
QTabBar::tab:selected { background: white; font-weight: bold; }
QPushButton { background: #ffb3a0; border: none; border-radius: 7px;
              padding: 6px 14px; color: #5a322c; font-weight: bold; }
QPushButton:hover { background: #ffa38c; }
QPushButton:disabled { background: #e3e3e3; color: #999; }
QPushButton.sub { background: #dceef4; color: #2e5c70; font-weight: normal; }
QPushButton.sub:hover { background: #c8e4ee; }
QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit, QTimeEdit {
    border: 1px solid #c4dde6; border-radius: 6px; padding: 5px 8px; background: white; }
QListWidget { border: 1px solid #dcebf0; border-radius: 8px; background: #fbfefe; }
QListWidget::item { padding: 6px 4px; }
QListWidget::item:selected { background: #ffe4db; color: #5a322c; }
QCalendarWidget QToolButton { color: #2e5c70; }
"""


class TodoDialog(QDialog):
    def __init__(self, parent=None, todo=None):
        super().__init__(parent)
        self.setWindowTitle("ToDoの編集" if todo else "ToDoの追加")
        self.setStyleSheet(STYLE)
        todo = todo or {}
        self.title_edit = QLineEdit(todo.get("title", ""))
        self.title_edit.setPlaceholderText("やること")
        self.has_due = QCheckBox("期限あり")
        self.has_due.setChecked(bool(todo.get("due")))
        self.due_edit = QDateEdit(QDate.fromString(todo["due"], "yyyy-MM-dd")
                                  if todo.get("due") else QDate.currentDate())
        self.due_edit.setCalendarPopup(True)
        self.due_edit.setEnabled(self.has_due.isChecked())
        self.has_due.toggled.connect(self.due_edit.setEnabled)
        self.priority = QComboBox()
        self.priority.addItems(PRIORITY_LABELS)
        self.priority.setCurrentIndex(int(todo.get("priority", 1)))

        form = QFormLayout(self)
        form.addRow("タイトル", self.title_edit)
        due_row = QHBoxLayout()
        due_row.addWidget(self.has_due)
        due_row.addWidget(self.due_edit)
        form.addRow("期限", due_row)
        form.addRow("優先度", self.priority)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.title_edit.setFocus()

    def _accept(self):
        if not self.title_edit.text().strip():
            QMessageBox.warning(self, APP_NAME, "タイトルを入力してください。")
            return
        self.accept()

    def values(self) -> dict:
        return {
            "title": self.title_edit.text().strip(),
            "due": self.due_edit.date().toString("yyyy-MM-dd")
                   if self.has_due.isChecked() else "",
            "priority": self.priority.currentIndex(),
        }


class EventDialog(QDialog):
    def __init__(self, parent=None, event=None, default_date=None):
        super().__init__(parent)
        self.setWindowTitle("予定の編集" if event else "予定の追加")
        self.setStyleSheet(STYLE)
        event = event or {}
        self.title_edit = QLineEdit(event.get("title", ""))
        self.title_edit.setPlaceholderText("予定のタイトル")
        date_str = event.get("date") or (default_date or date.today()).isoformat()
        self.date_edit = QDateEdit(QDate.fromString(date_str, "yyyy-MM-dd"))
        self.date_edit.setCalendarPopup(True)
        self.has_time = QCheckBox("時間あり")
        self.has_time.setChecked(bool(event.get("time")))
        self.time_edit = QTimeEdit()
        if event.get("time"):
            self.time_edit.setTime(QTime.fromString(event["time"], "HH:mm"))
        else:
            self.time_edit.setTime(QTime.currentTime())
        self.time_edit.setEnabled(self.has_time.isChecked())
        self.has_time.toggled.connect(self.time_edit.setEnabled)
        self.notify = QCheckBox("ミニ水槽から通知する")
        self.notify.setChecked(event.get("notify", True))
        self.memo_edit = QLineEdit(event.get("memo", ""))
        self.memo_edit.setPlaceholderText("メモ（任意）")

        form = QFormLayout(self)
        form.addRow("タイトル", self.title_edit)
        form.addRow("日付", self.date_edit)
        time_row = QHBoxLayout()
        time_row.addWidget(self.has_time)
        time_row.addWidget(self.time_edit)
        form.addRow("時間", time_row)
        form.addRow("", self.notify)
        form.addRow("メモ", self.memo_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.title_edit.setFocus()

    def _accept(self):
        if not self.title_edit.text().strip():
            QMessageBox.warning(self, APP_NAME, "タイトルを入力してください。")
            return
        self.accept()

    def values(self) -> dict:
        return {
            "title": self.title_edit.text().strip(),
            "date": self.date_edit.date().toString("yyyy-MM-dd"),
            "time": self.time_edit.time().toString("HH:mm")
                    if self.has_time.isChecked() else "",
            "notify": self.notify.isChecked(),
            "memo": self.memo_edit.text().strip(),
        }


class MainWindow(QMainWindow):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.store = controller.store
        self.setWindowTitle(f"{APP_NAME} — メイン")
        self.resize(760, 560)
        self.setStyleSheet(STYLE)
        self.setFont(QFont("Yu Gothic UI", 10))

        tabs = QTabWidget()
        tabs.addTab(self._build_todo_tab(), "ToDo")
        tabs.addTab(self._build_calendar_tab(), "予定表")
        tabs.addTab(self._build_timer_tab(), "タイマー")
        tabs.addTab(self._build_memo_tab(), "メモ")
        self.setCentralWidget(tabs)
        self.refresh_all()

    def closeEvent(self, event):
        # メインを閉じても水槽は常駐し続ける（終了は水槽の右クリックから）
        event.ignore()
        self.hide()

    def refresh_all(self):
        self.refresh_todos()
        self.refresh_events()
        self.refresh_timer_tab()

    # -- ToDo ---------------------------------------------------------------
    def _build_todo_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        row = QHBoxLayout()
        self.todo_input = QLineEdit()
        self.todo_input.setPlaceholderText("やることを入力して Enter（期限や優先度は「詳しく追加」から）")
        self.todo_input.returnPressed.connect(self._quick_add_todo)
        add_btn = QPushButton("追加")
        add_btn.clicked.connect(self._quick_add_todo)
        detail_btn = QPushButton("詳しく追加")
        detail_btn.setProperty("class", "sub")
        detail_btn.clicked.connect(lambda: self._edit_todo(None))
        row.addWidget(self.todo_input, 1)
        row.addWidget(add_btn)
        row.addWidget(detail_btn)
        layout.addLayout(row)

        self.todo_list = QListWidget()
        self.todo_list.itemChanged.connect(self._todo_checked)
        self.todo_list.itemDoubleClicked.connect(
            lambda item: self._edit_todo(item.data(Qt.ItemDataRole.UserRole)))
        layout.addWidget(self.todo_list, 1)

        bottom = QHBoxLayout()
        self.show_done = QCheckBox("完了したタスクも表示")
        self.show_done.setChecked(True)
        self.show_done.toggled.connect(self.refresh_todos)
        edit_btn = QPushButton("編集")
        edit_btn.setProperty("class", "sub")
        edit_btn.clicked.connect(lambda: self._edit_todo(self._selected_todo_id()))
        del_btn = QPushButton("削除")
        del_btn.setProperty("class", "sub")
        del_btn.clicked.connect(self._delete_todo)
        clear_btn = QPushButton("完了済みを消す")
        clear_btn.setProperty("class", "sub")
        clear_btn.clicked.connect(self._clear_done)
        bottom.addWidget(self.show_done)
        bottom.addStretch(1)
        bottom.addWidget(edit_btn)
        bottom.addWidget(del_btn)
        bottom.addWidget(clear_btn)
        layout.addLayout(bottom)
        self.todo_summary = QLabel()
        layout.addWidget(self.todo_summary)
        return w

    def _quick_add_todo(self):
        title = self.todo_input.text().strip()
        if not title:
            return
        self.store.data["todos"].append({
            "id": uuid.uuid4().hex, "title": title, "done": False,
            "due": "", "priority": 1,
            "created": datetime.now().isoformat(timespec="seconds"),
        })
        self.todo_input.clear()
        self.store.save()
        self.refresh_todos()

    def _selected_todo_id(self):
        item = self.todo_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _find_todo(self, todo_id):
        return next((t for t in self.store.data["todos"] if t["id"] == todo_id), None)

    def _edit_todo(self, todo_id):
        todo = self._find_todo(todo_id) if todo_id else None
        if todo_id and todo is None:
            return
        dialog = TodoDialog(self, todo)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if todo is None:
            todo = {"id": uuid.uuid4().hex, "done": False,
                    "created": datetime.now().isoformat(timespec="seconds")}
            self.store.data["todos"].append(todo)
        todo.update(dialog.values())
        self.store.save()
        self.refresh_todos()

    def _delete_todo(self):
        todo = self._find_todo(self._selected_todo_id())
        if todo and QMessageBox.question(
                self, APP_NAME, f"「{todo['title']}」を削除しますか？") \
                == QMessageBox.StandardButton.Yes:
            self.store.data["todos"].remove(todo)
            self.store.save()
            self.refresh_todos()

    def _clear_done(self):
        done = [t for t in self.store.data["todos"] if t.get("done")]
        if done and QMessageBox.question(
                self, APP_NAME, f"完了済み {len(done)} 件を削除しますか？") \
                == QMessageBox.StandardButton.Yes:
            self.store.data["todos"] = [t for t in self.store.data["todos"]
                                         if not t.get("done")]
            self.store.save()
            self.refresh_todos()

    def _todo_checked(self, item):
        todo = self._find_todo(item.data(Qt.ItemDataRole.UserRole))
        if todo is None:
            return
        done = item.checkState() == Qt.CheckState.Checked
        if todo.get("done") != done:
            todo["done"] = done
            todo["completed_at"] = datetime.now().isoformat(timespec="seconds") if done else ""
            self.store.save()
            QTimer.singleShot(0, self.refresh_todos)

    def refresh_todos(self):
        if not hasattr(self, "todo_list"):
            return
        self.todo_list.blockSignals(True)
        self.todo_list.clear()
        today = date.today().isoformat()
        todos = sort_todos(self.store.data["todos"])
        shown = 0
        for todo in todos:
            if todo.get("done") and not self.show_done.isChecked():
                continue
            shown += 1
            parts = [todo["title"]]
            if todo.get("priority") == 2:
                parts.append("★高")
            if todo.get("due"):
                parts.append(f"期限 {todo['due'][5:].replace('-', '/')}")
            item = QListWidgetItem("　".join(parts))
            item.setData(Qt.ItemDataRole.UserRole, todo["id"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if todo.get("done")
                               else Qt.CheckState.Unchecked)
            if todo.get("done"):
                item.setForeground(QColor(160, 160, 160))
                font = item.font()
                font.setStrikeOut(True)
                item.setFont(font)
            elif todo.get("due") and todo["due"] < today:
                item.setForeground(QColor(205, 60, 50))
            elif todo.get("due") == today:
                item.setForeground(QColor(220, 130, 30))
            self.todo_list.addItem(item)
        self.todo_list.blockSignals(False)
        remaining = sum(1 for t in todos if not t.get("done"))
        self.todo_summary.setText(f"未完了 {remaining} 件 / 全 {len(todos)} 件")

    # -- 予定表 -------------------------------------------------------------
    def _build_calendar_tab(self):
        w = QWidget()
        layout = QHBoxLayout(w)
        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(True)
        self.calendar.selectionChanged.connect(self.refresh_events)
        layout.addWidget(self.calendar, 3)

        right = QVBoxLayout()
        self.event_date_label = QLabel()
        self.event_date_label.setFont(QFont("Yu Gothic UI", 11, QFont.Weight.Bold))
        right.addWidget(self.event_date_label)
        self.event_list = QListWidget()
        self.event_list.itemDoubleClicked.connect(
            lambda item: self._edit_event(item.data(Qt.ItemDataRole.UserRole)))
        right.addWidget(self.event_list, 1)
        btn_row = QHBoxLayout()
        add_btn = QPushButton("予定を追加")
        add_btn.clicked.connect(lambda: self._edit_event(None))
        edit_btn = QPushButton("編集")
        edit_btn.setProperty("class", "sub")
        edit_btn.clicked.connect(lambda: self._edit_event(self._selected_event_id()))
        del_btn = QPushButton("削除")
        del_btn.setProperty("class", "sub")
        del_btn.clicked.connect(self._delete_event)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(edit_btn)
        btn_row.addWidget(del_btn)
        right.addLayout(btn_row)
        layout.addLayout(right, 2)
        return w

    def _selected_date(self) -> date:
        qd = self.calendar.selectedDate()
        return date(qd.year(), qd.month(), qd.day())

    def _selected_event_id(self):
        item = self.event_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _find_event(self, event_id):
        return next((e for e in self.store.data["events"] if e["id"] == event_id), None)

    def _edit_event(self, event_id):
        event = self._find_event(event_id) if event_id else None
        if event_id and event is None:
            return
        dialog = EventDialog(self, event, default_date=self._selected_date())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if event is None:
            event = {"id": uuid.uuid4().hex}
            self.store.data["events"].append(event)
        event.update(dialog.values())
        # 通知済みフラグを外して、変更後の時刻で再通知できるようにする
        key = f"{event['date']}:{event['id']}"
        self.store.data["notified"] = [k for k in self.store.data["notified"] if k != key]
        self.store.save()
        self.refresh_events()

    def _delete_event(self):
        event = self._find_event(self._selected_event_id())
        if event and QMessageBox.question(
                self, APP_NAME, f"「{event['title']}」を削除しますか？") \
                == QMessageBox.StandardButton.Yes:
            self.store.data["events"].remove(event)
            self.store.save()
            self.refresh_events()

    def refresh_events(self):
        if not hasattr(self, "event_list"):
            return
        selected = self._selected_date()
        weekdays = "月火水木金土日"
        self.event_date_label.setText(
            f"{selected.month}月{selected.day}日（{weekdays[selected.weekday()]}）の予定")
        self.event_list.clear()
        day_events = [e for e in self.store.data["events"]
                      if e.get("date") == selected.isoformat()]
        day_events.sort(key=lambda e: e.get("time") or "99:99")
        if not day_events:
            item = QListWidgetItem("予定はありません")
            item.setForeground(QColor(150, 150, 150))
            self.event_list.addItem(item)
        for event in day_events:
            text = f"{event['time']}　" if event.get("time") else "終日　"
            text += event["title"]
            if event.get("memo"):
                text += f"\n　　　{event['memo']}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, event["id"])
            self.event_list.addItem(item)
        # 予定のある日をカレンダー上で目立たせる
        fmt = QTextCharFormat()
        fmt.setBackground(QColor(255, 228, 219))
        fmt.setFontWeight(QFont.Weight.Bold)
        marked = set()
        for event in self.store.data["events"]:
            try:
                y, m, d = map(int, event["date"].split("-"))
                qd = QDate(y, m, d)
            except Exception:
                continue
            marked.add(qd)
            self.calendar.setDateTextFormat(qd, fmt)
        for qd in getattr(self, "_marked_dates", set()) - marked:
            self.calendar.setDateTextFormat(qd, QTextCharFormat())
        self._marked_dates = marked

    # -- タイマー／設定 -----------------------------------------------------
    def _build_timer_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        self.timer_status = QLabel()
        self.timer_status.setFont(QFont("Yu Gothic UI", 16, QFont.Weight.Bold))
        self.timer_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.timer_status)
        self.stats_label = QLabel()
        self.stats_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.stats_label)

        btn_row = QHBoxLayout()
        self.toggle_btn = QPushButton("開始")
        self.toggle_btn.clicked.connect(self.controller.toggle_timer)
        reset_btn = QPushButton("リセット")
        reset_btn.setProperty("class", "sub")
        reset_btn.clicked.connect(self.controller.reset_timer)
        skip_btn = QPushButton("次のフェーズへ")
        skip_btn.setProperty("class", "sub")
        skip_btn.clicked.connect(lambda: self.controller.finish_phase(manual=True))
        btn_row.addStretch(1)
        btn_row.addWidget(self.toggle_btn)
        btn_row.addWidget(reset_btn)
        btn_row.addWidget(skip_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        s = self.store.settings
        form = QFormLayout()
        self.work_spin = QSpinBox(minimum=1, maximum=180, value=int(s["work_min"]),
                                  suffix=" 分")
        self.break_spin = QSpinBox(minimum=1, maximum=60, value=int(s["break_min"]),
                                   suffix=" 分")
        self.long_break_spin = QSpinBox(minimum=1, maximum=120,
                                        value=int(s["long_break_min"]), suffix=" 分")
        self.use_long_break = QCheckBox("◯回ごとに長めの休憩を入れる")
        self.use_long_break.setChecked(bool(s["use_long_break"]))
        self.cycles_spin = QSpinBox(minimum=2, maximum=12,
                                    value=int(s["cycles_before_long_break"]),
                                    suffix=" 回ごと")
        self.sound_check = QCheckBox("切り替わりで音を鳴らす")
        self.sound_check.setChecked(bool(s["sound"]))
        self.auto_check = QCheckBox("作業と休憩を自動で繰り返す")
        self.auto_check.setChecked(bool(s["auto_start_next"]))
        self.top_check = QCheckBox("水槽を常に最前面に出す")
        self.top_check.setChecked(bool(s["always_on_top"]))
        self.notify_spin = QSpinBox(minimum=0, maximum=120,
                                    value=int(s["notify_min_before"]),
                                    suffix=" 分前に通知")
        self.scale_slider = QSlider(Qt.Orientation.Horizontal, minimum=70,
                                    maximum=140, value=int(s["tank_scale"] * 100))
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal, minimum=40,
                                      maximum=100, value=int(s["tank_opacity"] * 100))
        form.addRow("作業時間", self.work_spin)
        form.addRow("休憩時間", self.break_spin)
        form.addRow("", self.use_long_break)
        form.addRow("長めの休憩", self.long_break_spin)
        form.addRow("長休憩の間隔", self.cycles_spin)
        form.addRow("予定の通知", self.notify_spin)
        form.addRow("水槽の大きさ", self.scale_slider)
        form.addRow("水槽の濃さ", self.opacity_slider)
        form.addRow("", self.sound_check)
        form.addRow("", self.auto_check)
        form.addRow("", self.top_check)
        layout.addLayout(form)

        self.startup_check = QCheckBox("Windows起動時に自動で開く")
        self.startup_check.setChecked(windows_startup_enabled())
        self.startup_check.setEnabled(sys.platform.startswith("win"))
        self.startup_check.toggled.connect(self._toggle_startup)
        layout.addWidget(self.startup_check)

        hint = QLabel("水槽の操作：ドラッグで移動／ダブルクリックで開始・一時停止／"
                      "右クリックでメニュー。メインを閉じても水槽は残ります。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)

        for spin in (self.work_spin, self.break_spin, self.long_break_spin,
                     self.cycles_spin, self.notify_spin):
            spin.valueChanged.connect(self._settings_changed)
        for check in (self.use_long_break, self.sound_check, self.auto_check,
                      self.top_check):
            check.toggled.connect(self._settings_changed)
        self.scale_slider.valueChanged.connect(self._settings_changed)
        self.opacity_slider.valueChanged.connect(self._settings_changed)
        return w

    def _toggle_startup(self, enabled):
        if not set_windows_startup(enabled):
            QMessageBox.warning(self, APP_NAME, "スタートアップ登録に失敗しました。")
            self.startup_check.blockSignals(True)
            self.startup_check.setChecked(not enabled)
            self.startup_check.blockSignals(False)

    def _settings_changed(self, *_):
        old = deepcopy(self.store.settings)
        s = self.store.settings
        s.update({
            "work_min": self.work_spin.value(),
            "break_min": self.break_spin.value(),
            "long_break_min": self.long_break_spin.value(),
            "use_long_break": self.use_long_break.isChecked(),
            "cycles_before_long_break": self.cycles_spin.value(),
            "sound": self.sound_check.isChecked(),
            "auto_start_next": self.auto_check.isChecked(),
            "always_on_top": self.top_check.isChecked(),
            "notify_min_before": self.notify_spin.value(),
            "tank_scale": self.scale_slider.value() / 100,
            "tank_opacity": self.opacity_slider.value() / 100,
        })
        self.store.save()
        self.controller.apply_settings(old)

    def refresh_timer_tab(self):
        if not hasattr(self, "timer_status"):
            return
        c = self.controller
        state = "動作中" if c.running else "停止中"
        self.timer_status.setText(
            f"{phase_label(c.phase)} {format_mmss(c.remaining)}（{state}）")
        self.toggle_btn.setText("一時停止" if c.running else "開始")
        stats = self.store.data["stats"]
        self.stats_label.setText(
            f"今日の作業 {stats.get('completed_today', 0)} 回"
            f" ／ 累計 {stats.get('total_completed', 0)} 回")

    # -- メモ ---------------------------------------------------------------
    def _build_memo_tab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.addWidget(QLabel("自由メモ（自動保存されます）"))
        self.memo_edit = QTextEdit()
        self.memo_edit.setPlainText(self.store.data.get("memo", ""))
        self._memo_timer = QTimer(self)
        self._memo_timer.setSingleShot(True)
        self._memo_timer.setInterval(600)
        self._memo_timer.timeout.connect(self._save_memo)
        self.memo_edit.textChanged.connect(self._memo_timer.start)
        layout.addWidget(self.memo_edit, 1)
        return w

    def _save_memo(self):
        self.store.data["memo"] = self.memo_edit.toPlainText()
        self.store.save()


# ---------------------------------------------------------------------------
# コントローラ（タイマー・通知・トレイ）
# ---------------------------------------------------------------------------

class Controller(QObject):
    def __init__(self, store: Store):
        super().__init__()
        self.store = store
        saved = store.data["timer"]
        self.phase = saved.get("phase", "work")
        self.completed_work = int(saved.get("completed_work", 0))
        self.total = phase_duration_sec(self.phase, store.settings)
        remaining = float(saved.get("remaining_sec", self.total))
        self.remaining = min(max(remaining, 1), self.total) \
            if 0 < remaining <= self.total else float(self.total)
        self.running = False  # 起動直後は必ず停止状態から（勝手に進まない）
        self._deadline = None

        self.tank = MendakoTank(store)
        self.main_window: MainWindow | None = None
        self.tank.toggle_requested.connect(self.toggle_timer)
        self.tank.reset_requested.connect(self.reset_timer)
        self.tank.main_requested.connect(self.open_main)
        self.tank.quit_requested.connect(self.quit)
        self.tank.moved.connect(self._tank_moved)

        self.tick = QTimer(self)
        self.tick.setInterval(200)
        self.tick.timeout.connect(self._on_tick)
        self.tick.start()
        self._last_schedule_check = 0.0
        self._last_save = 0.0
        self._sync_views()
        self._setup_tray()

    # -- タイマー -----------------------------------------------------------
    def toggle_timer(self):
        if self.running:
            self.remaining = max(0.0, self._deadline - time.monotonic())
            self.running = False
            self._deadline = None
        else:
            self._deadline = time.monotonic() + self.remaining
            self.running = True
        self._persist_timer()
        self._sync_views()

    def reset_timer(self):
        self.phase = "work"
        self.completed_work = 0
        self.total = phase_duration_sec("work", self.store.settings)
        self.remaining = float(self.total)
        self.running = False
        self._deadline = None
        self.tank.show_message("リセットしたよ")
        self._persist_timer()
        self._sync_views()

    def finish_phase(self, manual: bool = False):
        finished = self.phase
        self.phase, self.completed_work = next_phase(
            finished, self.completed_work, self.store.settings)
        self.total = phase_duration_sec(self.phase, self.store.settings)
        self.remaining = float(self.total)
        if finished == "work" and not manual:
            self._record_completed()
        if self.store.settings.get("sound"):
            play_chime("work_done" if finished == "work" else "break_done")
        messages = {
            "work": "休憩おわり、作業しよう",
            "break": "おつかれさま、休憩しよう",
            "long_break": "おつかれさま、長めに休もう",
        }
        self.tank.show_message(messages[self.phase], seconds=8)
        if self.store.settings.get("auto_start_next", True):
            self.running = True
            self._deadline = time.monotonic() + self.remaining
        else:
            self.running = False
            self._deadline = None
        self._persist_timer()
        self._sync_views()

    def _record_completed(self):
        stats = self.store.data["stats"]
        today = date.today().isoformat()
        if stats.get("date") != today:
            stats["date"] = today
            stats["completed_today"] = 0
        stats["completed_today"] = int(stats.get("completed_today", 0)) + 1
        stats["total_completed"] = int(stats.get("total_completed", 0)) + 1

    def apply_settings(self, old: dict):
        new = self.store.settings
        # 停止中で手つかず（満タン）なら、新しい時間に合わせる
        if not self.running and abs(self.remaining - self.total) < 1:
            self.total = phase_duration_sec(self.phase, new)
            self.remaining = float(self.total)
        else:
            self.total = max(self.total, phase_duration_sec(self.phase, new)) \
                if self.running else self.total
        if old.get("always_on_top") != new.get("always_on_top") \
                or old.get("tank_opacity") != new.get("tank_opacity"):
            self.tank.apply_window_flags()
        if old.get("tank_scale") != new.get("tank_scale"):
            self.tank.apply_size()
            self.tank.place_bottom_right()
        self._sync_views()

    def _on_tick(self):
        now_mono = time.monotonic()
        if self.running and self._deadline is not None:
            self.remaining = self._deadline - now_mono
            if self.remaining <= 0:
                self.finish_phase()
                return
            self._sync_views()
        else:
            # 停止中も時計表示を更新する
            self.tank.update()
        if now_mono - self._last_schedule_check > 20:
            self._last_schedule_check = now_mono
            self._check_schedule()
        if now_mono - self._last_save > 30:
            self._last_save = now_mono
            self._persist_timer(save=False)
            self.store.save()

    def _check_schedule(self):
        """時間つき予定を、設定した分数前にミニ水槽から通知する。"""
        now = datetime.now()
        notify_min = int(self.store.settings.get("notify_min_before", 10))
        notified = self.store.data["notified"]
        changed = False
        for event in self.store.data["events"]:
            if not event.get("notify", True) or not event.get("time"):
                continue
            try:
                start = datetime.fromisoformat(f"{event['date']}T{event['time']}")
            except Exception:
                continue
            key = f"{event['date']}:{event['id']}"
            if key in notified:
                continue
            delta_min = (start - now).total_seconds() / 60
            if 0 <= delta_min <= notify_min:
                when = "まもなく" if delta_min < 1 else f"あと{int(math.ceil(delta_min))}分"
                self.tank.show_message(f"{when} {event['time']} {event['title']}",
                                       seconds=12)
                if self.store.settings.get("sound"):
                    play_chime("break_done")
                notified.append(key)
                changed = True
        # 古い通知済みキーを掃除
        cutoff = (date.today() - timedelta(days=7)).isoformat()
        pruned = [k for k in notified if k[:10] >= cutoff]
        if pruned != notified:
            self.store.data["notified"] = pruned
            changed = True
        if changed:
            self.store.save()

    # -- 画面・保存 ---------------------------------------------------------
    def _sync_views(self):
        self.tank.set_timer_state(self.phase, self.remaining, self.total, self.running)
        self.tank.update()
        if self.main_window is not None and self.main_window.isVisible():
            self.main_window.refresh_timer_tab()

    def _persist_timer(self, save: bool = True):
        self.store.data["timer"] = {
            "phase": self.phase,
            "remaining_sec": round(self.remaining, 1),
            "running": self.running,
            "completed_work": self.completed_work,
        }
        if save:
            self.store.save()

    def _tank_moved(self, x, y):
        self.store.data["tank_pos"] = [x, y]
        self.store.save()

    def open_main(self):
        if self.main_window is None:
            self.main_window = MainWindow(self)
        self.main_window.refresh_all()
        self.main_window.show()
        self.main_window.raise_()
        self.main_window.activateWindow()

    def quit(self):
        self._persist_timer()
        QApplication.instance().quit()

    # -- トレイ -------------------------------------------------------------
    def _setup_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        pm = QPixmap(64, 64)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(QColor(255, 168, 148))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(8, 12, 48, 40))
        p.setBrush(QColor(70, 42, 44))
        p.drawEllipse(QPointF(24, 32), 3.5, 4.5)
        p.drawEllipse(QPointF(40, 32), 3.5, 4.5)
        p.end()
        self.tray = QSystemTrayIcon(QIcon(pm), self)
        self.tray.setToolTip(APP_NAME)
        menu = QMenu()
        act_main = QAction("メインアプリを開く", self)
        act_main.triggered.connect(self.open_main)
        act_toggle = QAction("タイマー開始/一時停止", self)
        act_toggle.triggered.connect(self.toggle_timer)
        act_quit = QAction("終了", self)
        act_quit.triggered.connect(self.quit)
        menu.addActions([act_main, act_toggle])
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.open_main()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None)
        self.tray.show()


def main() -> int:
    portable = "--portable" in sys.argv
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)  # 水槽が常駐するので勝手に終わらない
    app.setFont(QFont("Yu Gothic UI", 10))

    store = Store(portable=portable)
    store.dir.mkdir(parents=True, exist_ok=True)

    # 二重起動防止
    lock = QLockFile(str(store.dir / "mendako.lock"))
    lock.setStaleLockTime(0)
    if "--allow-multiple" not in sys.argv and not lock.tryLock(100):
        QMessageBox.information(None, APP_NAME,
                                "めんだこ水槽はすでに起動しています。\n"
                                "画面右下の水槽を右クリックしてください。")
        return 0

    controller = Controller(store)
    controller.tank.show()
    controller.tank.place_bottom_right()
    if "--main" in sys.argv:
        controller.open_main()

    # 開発用: スクリーンショットを撮って終了する
    for arg in sys.argv:
        if arg.startswith("--screenshot="):
            path = arg.split("=", 1)[1]
            if "--demo" in sys.argv:
                controller.toggle_timer()
                controller.tank.mx, controller.tank.my = 105, 100
            def grab():
                controller.tank.grab().save(path)
                app.quit()
            QTimer.singleShot(900, grab)
        if arg.startswith("--screenshot-main="):
            path = arg.split("=", 1)[1]
            controller.open_main()
            def grab_main():
                controller.main_window.grab().save(path)
                app.quit()
            QTimer.singleShot(900, grab_main)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
