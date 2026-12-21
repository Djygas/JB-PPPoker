"""
pppoker_client_final.py
═══════════════════════════════════════════════════════════
  PPPoker Client — финальная версия с автоотчётом.

  Если карты не распознаются — автоматически создаёт
  диагностический файл на рабочем столе для отладки.

  Установка:
      pip install PyQt5 opencv-python numpy mss Pillow psutil

  Запуск:
      python pppoker_client_final.py

  Сборка EXE:
      python build_exe.py
═══════════════════════════════════════════════════════════
"""

import sys
import os
import json
import time
import platform
import threading
import subprocess
from typing import Optional
from dataclasses import dataclass, field, asdict
from collections import defaultdict
from datetime import datetime

import numpy as np
import cv2
import mss

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QGridLayout, QLabel, QPushButton, QFrame,
    QTabWidget, QTextEdit, QProgressBar, QCheckBox, QMessageBox
)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QObject
from PyQt5.QtGui import QFont, QPainter, QColor, QLinearGradient, QPen, QBrush


# ═══════════════════════════════════════════════════════════════
#  МОДЕЛИ ДАННЫХ
# ═══════════════════════════════════════════════════════════════

RANKS = {2:'2',3:'3',4:'4',5:'5',6:'6',7:'7',8:'8',9:'9',
         10:'10',11:'J',12:'Q',13:'K',14:'A'}
SUITS = {0:'♣', 1:'♦', 2:'♥', 3:'♠'}
SUIT_CODES = {0:'c', 1:'d', 2:'h', 3:'s'}

@dataclass
class Card:
    rank: int   # 2-14
    suit: int   # 0-3
    @property
    def display(self): return f"{RANKS[self.rank]}{SUITS[self.suit]}"
    @property
    def is_red(self): return self.suit in (1,2)
    def __repr__(self): return self.display
    def __eq__(self, o): return isinstance(o,Card) and self.rank==o.rank and self.suit==o.suit
    def __hash__(self): return hash((self.rank,self.suit))

@dataclass
class SeatData:
    seat: int
    cards: list = field(default_factory=list)
    is_hero: bool = False
    is_folded: bool = False

@dataclass
class TableData:
    seats: list = field(default_factory=list)
    board: list = field(default_factory=list)
    phase: str = ""
    source: str = ""
    confidence: float = 0.0
    timestamp: float = 0.0


# ═══════════════════════════════════════════════════════════════
#  ДИАГНОСТИКА — создание отчёта при сбое
# ═══════════════════════════════════════════════════════════════

def _desktop_dir() -> str:
    """Возвращает реальный путь к рабочему столу пользователя (русская Windows)."""
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        # CSIDL_DESKTOPDIRECTORY = 0x10
        if ctypes.windll.shell32.SHGetFolderPathW(0, 0x10, 0, 0, buf) == 0 and buf.value:
            if os.path.isdir(buf.value):
                return buf.value
    except Exception:
        pass
    for name in ("Desktop", "Рабочий стол"):
        p = os.path.join(os.path.expanduser("~"), name)
        if os.path.isdir(p):
            return p
    return os.getcwd()


def _imwrite(path: str, img) -> bool:
    """cv2.imwrite, устойчивый к кириллице в пути (Windows)."""
    try:
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return False
        with open(path, "wb") as f:
            f.write(buf.tobytes())
        return True
    except Exception:
        return False


class DiagnosticsReport:
    """
    Собирает диагностическую информацию и сохраняет на рабочий стол.

    Что попадает в отчёт:
    1. Скриншот экрана (PNG) — чтобы видеть что видит CV
    2. Область стола — координаты найденного стола
    3. Обнаруженные прямоугольники — все найденные "карты"
    4. Результаты каждого метода — memory, cv, network
    5. Информация о PPPoker — процесс, DLL, порты
    6. Калибровка — размеры карт, позиции
    7. Лог событий — что происходило
    """

    def __init__(self):
        self.screenshot = None           # np.ndarray
        self.table_rect = None           # (x, y, w, h)
        self.card_regions = []           # [(x,y,w,h), ...]
        self.detected_cards = []         # [Card, ...]
        self.method_results = {}         # {method: {available, score, error, data}}
        self.pppoker_info = {}           # {pid, name, dlls, ports}
        self.calibration = {}            # {card_w, card_h, num_seats}
        self.log_entries = []            # [str, ...]
        self.memory_samples = []         # [(keyword, count), ...]
        self.screenshot_annotations = None  # аннотированный скриншот

    def add_log(self, message: str):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log_entries.append(f"[{ts}] {message}")

    def add_method_result(self, method: str, available: bool, score: float,
                          error: str = "", data: TableData = None):
        self.method_results[method] = {
            'available': available,
            'score': score,
            'error': error,
            'has_data': data is not None,
            'num_seats': len(data.seats) if data else 0,
            'num_board': len(data.board) if data else 0,
            'cards': [c.display for c in data.board] if data else [],
            'seat_cards': [
                [c.display for c in s.cards] for s in data.seats
            ] if data else [],
        }

    def add_pppoker_info(self, info: dict):
        self.pppoker_info = info

    def add_memory_samples(self, samples: list):
        self.memory_samples = samples

    def set_calibration(self, card_w, card_h, table_rect, num_seats):
        self.calibration = {
            'card_width': card_w,
            'card_height': card_h,
            'table_rect': list(table_rect) if table_rect else None,
            'num_seats': num_seats,
        }

    def annotate_screenshot(self):
        """Рисует на скриншоте что было обнаружено."""
        if self.screenshot is None:
            return

        img = self.screenshot.copy()

        # Рамка стола (зелёная)
        if self.table_rect:
            tx, ty, tw, th = self.table_rect
            cv2.rectangle(img, (tx, ty), (tx+tw, ty+th), (0, 255, 0), 3)
            cv2.putText(img, "TABLE", (tx+5, ty+20),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)

        # Обнаруженные карты (жёлтые рамки)
        for i, (x, y, w, h) in enumerate(self.card_regions):
            cv2.rectangle(img, (x, y), (x+w, y+h), (0, 255, 255), 2)
            cv2.putText(img, f"C{i}", (x, y-5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)

        # Распознанные карты (текст)
        for i, card in enumerate(self.detected_cards):
            if i < len(self.card_regions):
                x, y, w, h = self.card_regions[i]
                cv2.putText(img, card.display, (x, y+h+15),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2)

        self.screenshot_annotations = img

    def save_to_desktop(self) -> dict:
        """
        Сохраняет полный отчёт на рабочий стол.

        Создаёт:
        1. PPPoker_Diagnostics_YYYY-MM-DD_HH-MM-SS.json  — данные
        2. PPPoker_Screenshot_YYYY-MM-DD_HH-MM-SS.png    — скриншот
        3. PPPoker_Annotated_YYYY-MM-DD_HH-MM-SS.png     — с аннотациями

        Returns:
            dict с путями к сохранённым файлам
        """
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

        # Определяем рабочий стол (корректно для русской Windows)
        desktop = _desktop_dir()

        files = {}

        # 1. Аннотируем скриншот
        self.annotate_screenshot()

        # 2. Сохраняем скриншот
        if self.screenshot is not None:
            screenshot_path = os.path.join(desktop, f"PPPoker_Screenshot_{timestamp}.png")
            _imwrite(screenshot_path, self.screenshot)
            files['screenshot'] = screenshot_path

        # 3. Сохраняем аннотированный скриншот
        if self.screenshot_annotations is not None:
            annotated_path = os.path.join(desktop, f"PPPoker_Annotated_{timestamp}.png")
            _imwrite(annotated_path, self.screenshot_annotations)
            files['annotated'] = annotated_path

        # 4. Сохраняем JSON отчёт
        report = {
            'report_version': '1.0',
            'generated_at': datetime.now().isoformat(),
            'platform': {
                'system': platform.system(),
                'release': platform.release(),
                'machine': platform.machine(),
                'python': sys.version,
            },
            'calibration': self.calibration,
            'table_rect': list(self.table_rect) if self.table_rect else None,
            'card_regions': [list(r) for r in self.card_regions],
            'detected_cards': [c.display for c in self.detected_cards],
            'method_results': self.method_results,
            'pppoker_info': self.pppoker_info,
            'memory_samples': self.memory_samples,
            'log_entries': self.log_entries[-200:],  # последние 200 записей
            'diagnosis': self._diagnose(),
            'recommendations': self._recommendations(),
        }

        json_path = os.path.join(desktop, f"PPPoker_Diagnostics_{timestamp}.json")
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump(report, f, indent=2, ensure_ascii=False, default=str)

        files['report'] = json_path

        return files

    def _diagnose(self) -> dict:
        """Автоматическая диагностика — что пошло не так."""
        issues = []

        # Проверяем каждый метод
        for method, result in self.method_results.items():
            if not result.get('available'):
                issues.append(f"Метод '{method}' недоступен: {result.get('error', 'неизвестно')}")
            elif result.get('score', 0) < 0.3:
                issues.append(f"Метод '{method}' даёт низкую точность: {result.get('score', 0):.0%}")

        # Проверяем скриншот
        if self.screenshot is None:
            issues.append("Скриншот не сделан")

        # Проверяем область стола
        if self.table_rect is None:
            issues.append("Область стола не определена")

        # Проверяем карты
        if not self.card_regions:
            issues.append("Не найдено ни одной карты на скриншоте")

        if not self.detected_cards:
            issues.append("Ни одна карта не распознана")

        # PPPoker
        if not self.pppoker_info:
            issues.append("PPPoker процесс не найден")

        severity = "critical" if len(issues) > 3 else "warning" if len(issues) > 1 else "info"

        return {
            'issues': issues,
            'severity': severity,
            'total_issues': len(issues),
        }

    def _recommendations(self) -> list:
        """Рекомендации по исправлению."""
        recs = []

        for method, result in self.method_results.items():
            if not result.get('available'):
                if method == 'memory':
                    recs.append("Memory: установите psutil (pip install psutil)")
                elif method == 'cv':
                    recs.append("CV: проверьте что mss и opencv установлены")
                elif method == 'network':
                    recs.append("Network: PPPoker не запущен или нет соединения")

        if self.table_rect is None:
            recs.append("Не определена область стола — PPPoker может быть свёрнут")

        if not self.card_regions:
            recs.append("Карты не найдены — попробуйте увеличить окно PPPoker")

        if not self.detected_cards:
            recs.append("Карты не распознаны — возможно, нужна калибровка размеров")

        if not recs:
            recs.append("Всё выглядит хорошо — проблема может быть во временном сбое")

        return recs


# ═══════════════════════════════════════════════════════════════
#  ДВИЖКИ ЗАХВАТА
# ═══════════════════════════════════════════════════════════════

def _find_poker_proc():
    """Ищет процесс PPPoker, исключая сам клиент (PPPokerClient.exe)."""
    import psutil
    me = os.getpid()
    keywords = ['pppoker', 'poker', 'clubgg', 'pokerbros']
    for p in psutil.process_iter(['pid', 'name']):
        try:
            if p.info['pid'] == me:
                continue
            name = (p.info['name'] or '').lower()
            if name.startswith('pppokerclient'):
                continue
            if any(k in name for k in keywords):
                return psutil.Process(p.info['pid'])
        except Exception:
            continue
    return None


class MemoryEngine:
    name = "memory"

    def __init__(self):
        self.proc = None
        self.available = False
        self.error = ""

    def test(self) -> bool:
        try:
            self.proc = _find_poker_proc()
            if self.proc is not None:
                self.available = True
                return True
            self.error = "PPPoker не запущен"
        except Exception as e:
            self.error = str(e)
        return False

    def capture(self) -> Optional[TableData]:
        if not self.proc:
            return None
        try:
            cards = []
            for m in self.proc.memory_maps()[:20]:
                try:
                    with open(m.path, 'rb') as f:
                        data = f.read(100 * 1024)
                    i = 0
                    while i < len(data) - 1:
                        r, s = data[i], data[i + 1]
                        if 2 <= r <= 14 and 0 <= s <= 3:
                            cards.append(Card(r, s))
                            i += 2
                        else:
                            i += 1
                    if len(cards) >= 4:
                        break
                except (PermissionError, IOError):
                    continue

            if len(cards) < 2:
                return None

            nb = min(5, len(cards) // 3)
            board = cards[-nb:] if nb else []
            pc = cards[:-nb] if nb else cards

            seats = []
            for i in range(0, len(pc) - 1, 2):
                seats.append(SeatData(
                    len(seats), [pc[i], pc[i + 1]],
                    is_hero=(len(seats) == 0)
                ))

            return TableData(seats, board, "", self.name, 0.5, time.time())
        except Exception as e:
            self.error = str(e)
        return None

    def get_info(self) -> dict:
        """Информация о процессе для отчёта."""
        if not self.proc:
            return {}
        try:
            info = {
                'pid': self.proc.pid,
                'name': self.proc.name(),
                'exe': self.proc.exe(),
                'dlls': [],
                'ports': [],
            }
            for m in self.proc.memory_maps()[:30]:
                info['dlls'].append(os.path.basename(m.path))
            for c in self.proc.net_connections(kind='inet')[:10]:
                if c.raddr:
                    info['ports'].append(c.raddr.port)
            return info
        except Exception:
            return {}

    def scan_memory_keywords(self) -> list:
        """Сканирует память на ключевые слова для отчёта."""
        results = []
        if not self.proc:
            return results

        keywords = ['card', 'hand', 'hole', 'deal', 'poker', 'flop',
                    'turn', 'river', 'board', 'seat', 'rank', 'suit',
                    'pot', 'chips', 'bet', 'raise', 'fold', 'call']

        for m in self.proc.memory_maps()[:30]:
            try:
                with open(m.path, 'rb') as f:
                    data = f.read(50 * 1024)
                text = data.decode('utf-8', errors='ignore').lower()

                for kw in keywords:
                    count = text.count(kw)
                    if count > 0:
                        results.append((kw, count))
            except (PermissionError, IOError):
                continue

        # Агрегируем
        aggregated = {}
        for kw, count in results:
            aggregated[kw] = aggregated.get(kw, 0) + count

        return sorted(aggregated.items(), key=lambda x: -x[1])


class CVEngine:
    name = "cv"

    def __init__(self):
        self.sct = None
        self.table_rect = None
        self.card_w = 60
        self.card_h = 84
        self.last_hash = None
        self.available = False
        self.error = ""
        self.card_regions = []        # для отчёта
        self.detected_cards = []      # для отчёта

    def test(self) -> bool:
        try:
            self.sct = mss.mss()
            ss = self.sct.grab(self.sct.monitors[1])
            img = np.array(ss)
            if img.shape[2] == 4:
                img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
            self.available = True
            self._calibrate(img)
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def _calibrate(self, img):
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        h, w = img.shape[:2]

        # Зелёный стол
        g = cv2.inRange(hsv, np.array([35, 30, 30]), np.array([90, 255, 255]))
        if np.sum(g > 0) / (h * w) > 0.1:
            k = np.ones((15, 15), np.uint8)
            g = cv2.morphologyEx(g, cv2.MORPH_CLOSE, k)
            c, _ = cv2.findContours(g, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if c:
                self.table_rect = cv2.boundingRect(max(c, key=cv2.contourArea))

        # Тёмный стол
        if not self.table_rect:
            d = cv2.inRange(hsv, np.array([0, 0, 0]), np.array([180, 80, 100]))
            if np.sum(d > 0) / (h * w) > 0.2:
                k = np.ones((15, 15), np.uint8)
                d = cv2.morphologyEx(d, cv2.MORPH_CLOSE, k)
                c, _ = cv2.findContours(d, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                if c:
                    self.table_rect = cv2.boundingRect(max(c, key=cv2.contourArea))

        # Fallback
        if not self.table_rect:
            mx, my = int(w * .15), int(h * .10)
            self.table_rect = (mx, my, w - 2 * mx, h - 2 * my)

        # Размер карт
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        _, b = cv2.threshold(gray, 185, 255, cv2.THRESH_BINARY)
        k = np.ones((3, 3), np.uint8)
        b = cv2.morphologyEx(b, cv2.MORPH_CLOSE, k)
        c, _ = cv2.findContours(b, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        ws, hs = [], []
        for cnt in c:
            x, y, cw, ch = cv2.boundingRect(cnt)
            if 25 <= cw <= 130 and 35 <= ch <= 160:
                ws.append(cw)
                hs.append(ch)

        if ws:
            self.card_w = int(np.mean(ws))
            self.card_h = int(np.mean(hs))

    def capture(self) -> Optional[TableData]:
        if not self.sct:
            return None
        try:
            if self.table_rect:
                tx, ty, tw, th = self.table_rect
                mon = {'left': tx, 'top': ty, 'width': tw, 'height': th}
            else:
                mon = self.sct.monitors[1]

            ss = self.sct.grab(mon)
            img = np.array(ss)
            if img.shape[2] == 4:
                img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)

            ih = hash(img.tobytes()[:500])
            if ih == self.last_hash:
                return None
            self.last_hash = ih

            return self._recognize(img)

        except Exception as e:
            self.error = str(e)
        return None

    def _recognize(self, img) -> Optional[TableData]:
        h, w = img.shape[:2]
        cw, ch = self.card_w, self.card_h

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        _, br = cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)
        k = np.ones((3, 3), np.uint8)
        br = cv2.morphologyEx(br, cv2.MORPH_CLOSE, k)
        c, _ = cv2.findContours(br, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        regions = []
        for cnt in c:
            x, y, rw, rh = cv2.boundingRect(cnt)
            a = rw / rh if rh > 0 else 0
            if cw * .5 <= rw <= cw * 2 and ch * .5 <= rh <= ch * 2 and .3 <= a <= 1.5:
                regions.append((x, y, rw, rh))

        # Сохраняем для отчёта
        self.card_regions = regions

        if not regions:
            return None

        regions.sort(key=lambda r: (r[1] // 50, r[0]))

        cx, cy = w // 2, h // 2
        board_r, player_r = [], []

        for r in regions:
            rx, ry, rw, rh = r
            rcx, rcy = rx + rw // 2, ry + rh // 2
            if abs(rcy - cy) < h * .2 and abs(rcx - cx) < w * .3:
                board_r.append(r)
            else:
                player_r.append(r)

        seats, board, p_cards = [], [], []

        for r in player_r:
            x, y, rw, rh = r
            crop = img[y:y + rh, x:x + rw]
            c = self._rec(crop)
            if c:
                p_cards.append(c)

        for i in range(0, len(p_cards) - 1, 2):
            seats.append(SeatData(
                len(seats), [p_cards[i], p_cards[i + 1]],
                is_hero=(len(seats) == 0)
            ))

        for r in board_r[:5]:
            x, y, rw, rh = r
            crop = img[y:y + rh, x:x + rw]
            c = self._rec(crop)
            if c:
                board.append(c)

        # Сохраняем для отчёта
        self.detected_cards = [c for s in seats for c in s.cards] + board

        phase = {0: "Pre-Flop", 3: "Flop", 4: "Turn", 5: "River"}.get(
            len(board), f"{len(board)} cards"
        )

        return TableData(seats, board, phase, self.name, 0.7, time.time())

    def _rec(self, cimg):
        if cimg is None or cimg.size == 0:
            return None

        best_rank, best_suit, best_score = None, None, 0.0

        for r in range(2, 15):
            for s in range(4):
                t = self._make_template(r, s)
                if t is None:
                    continue
                g = cv2.cvtColor(cimg, cv2.COLOR_BGR2GRAY) if len(cimg.shape) == 3 else cimg
                g = cv2.resize(g, (t.shape[1], t.shape[0]))
                sc = cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED)[0][0]
                if sc > best_score:
                    best_score = sc
                    best_rank = r
                    best_suit = s

        if best_score > 0.5:
            return Card(best_rank, best_suit)

        suit = self._detect_suit(cimg)
        if best_rank and suit is not None:
            return Card(best_rank, suit)
        if best_rank:
            return Card(best_rank, 0)

        return None

    def _make_template(self, rank, suit):
        w, h = self.card_w, self.card_h
        img = np.ones((h, w, 3), dtype=np.uint8) * 248
        color = (0, 0, 180) if suit in (1, 2) else (60, 60, 60)
        cv2.putText(img, RANKS[rank], (3, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
        cv2.putText(img, {0:'C', 1:'D', 2:'H', 3:'S'}[suit],
                    (w // 2 - 7, h - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2, cv2.LINE_AA)
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    def _detect_suit(self, cimg):
        if len(cimg.shape) == 2:
            return None
        hsv = cv2.cvtColor(cimg, cv2.COLOR_BGR2HSV)
        red = (cv2.inRange(hsv, np.array([0, 80, 80]), np.array([10, 255, 255])) |
               cv2.inRange(hsv, np.array([170, 80, 80]), np.array([180, 255, 255])))
        dark = cv2.inRange(hsv, np.array([0, 0, 0]), np.array([180, 255, 80]))
        rp = np.sum(red > 0)
        dp = np.sum(dark > 0)
        total = cimg.shape[0] * cimg.shape[1]
        if rp > dp and rp > total * 0.02:
            return 2
        if dp > total * 0.05:
            return 3
        return None


class NetworkEngine:
    name = "network"

    def __init__(self):
        self.available = False
        self.error = ""
        self.proc = None

    def test(self) -> bool:
        try:
            self.proc = _find_poker_proc()
            if self.proc is not None and self.proc.net_connections(kind='inet'):
                self.available = True
                return True
            self.error = "PPPoker не запущен или нет соединений"
        except Exception as e:
            self.error = str(e)
        return False

    def capture(self):
        return None

    def get_info(self) -> dict:
        if not self.proc:
            return {}
        try:
            conns = self.proc.net_connections(kind='inet')
            return {
                'connections': len(conns),
                'ports': list(set(c.raddr.port for c in conns if c.raddr)),
            }
        except Exception:
            return {}

# pppoker_client_final.py  (продолжение)

# ═══════════════════════════════════════════════════════════════
#  МЕНЕДЖЕР ЗАХВАТА С ДИАГНОСТИКОЙ
# ═══════════════════════════════════════════════════════════════

class CaptureManager(QObject):
    data_ready = pyqtSignal(object)
    status = pyqtSignal(str)
    method_changed = pyqtSignal(str)
    test_progress = pyqtSignal(int, str)
    diagnostics_ready = pyqtSignal(dict)  # сигнал когда отчёт готов

    def __init__(self):
        super().__init__()

        self.engines = {
            'memory': MemoryEngine(),
            'cv': CVEngine(),
            'network': NetworkEngine(),
        }

        self.active = None
        self.fallback = None
        self.scores = {}
        self.phase = "idle"
        self.fail_counts = defaultdict(int)
        self._timer = None
        self.latest = None

        # Диагностика
        self.diagnostics = DiagnosticsReport()
        self.first_hand_seen = False
        self.diagnostics_saved = False
        self.switch_count = 0

    def start(self):
        self.phase = "testing"
        self.diagnostics.add_log("Запуск тестирования методов")
        self.status.emit("Тестирование методов...")
        self.test_progress.emit(0, "Начало...")
        QTimer.singleShot(300, self._test_all)

    def _test_all(self):
        methods = list(self.engines.keys())

        for i, name in enumerate(methods):
            eng = self.engines[name]
            pct = int((i + 1) / len(methods) * 80)
            self.test_progress.emit(pct, f"Тест: {name}...")
            self.diagnostics.add_log(f"Тестирование метода: {name}")

            try:
                ok = eng.test()
                self.diagnostics.add_log(f"  {name}: {'доступен' if ok else 'недоступен'} ({eng.error})")

                if ok:
                    data = eng.capture()
                    if data and len(data.seats) > 0:
                        score = self._score(data)
                        self.diagnostics.add_log(f"  {name}: найдено {len(data.seats)} мест, score={score:.0%}")
                    else:
                        score = 0.3
                        self.diagnostics.add_log(f"  {name}: данных пока нет")

                    self.scores[name] = score
                    self.diagnostics.add_method_result(
                        name, True, score, "", data
                    )
                else:
                    self.scores[name] = 0.0
                    self.diagnostics.add_method_result(
                        name, False, 0.0, eng.error
                    )

            except Exception as e:
                self.scores[name] = 0.0
                self.diagnostics.add_method_result(name, False, 0.0, str(e))
                self.diagnostics.add_log(f"  {name}: ОШИБКА — {e}")

        # Собираем информацию о PPPoker для отчёта
        self._collect_diagnostics()

        self.test_progress.emit(85, "Выбор лучшего...")
        self.diagnostics.add_log("Выбор лучшего метода")
        QTimer.singleShot(300, self._select)

    def _collect_diagnostics(self):
        """Собирает диагностическую информацию."""
        # Скриншот
        try:
            with mss.mss() as sct:
                ss = sct.grab(sct.monitors[1])
                img = np.array(ss)
                if img.shape[2] == 4:
                    img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
                self.diagnostics.screenshot = img
                self.diagnostics.add_log(f"Скриншот: {img.shape[1]}x{img.shape[0]}")
        except Exception as e:
            self.diagnostics.add_log(f"Ошибка скриншота: {e}")

        # Область стола и калибровка из CV
        cv_eng = self.engines.get('cv')
        if cv_eng:
            self.diagnostics.set_calibration(
                cv_eng.card_w, cv_eng.card_h,
                cv_eng.table_rect, 6
            )
            self.diagnostics.table_rect = cv_eng.table_rect
            self.diagnostics.card_regions = cv_eng.card_regions
            self.diagnostics.detected_cards = cv_eng.detected_cards

        mem_eng = self.engines.get('memory')
        if mem_eng and mem_eng.available:
            pppoker_info = mem_eng.get_info()
            self.diagnostics.add_pppoker_info(pppoker_info)
            self.diagnostics.add_log(
                f"PPPoker: PID={pppoker_info.get('pid')}, "
                f"Name={pppoker_info.get('name')}"
            )

            # Сканируем память на ключевые слова
            keywords = mem_eng.scan_memory_keywords()
            self.diagnostics.add_memory_samples(keywords)
            if keywords:
                top = ", ".join(f"{kw}({cnt})" for kw, cnt in keywords[:5])
                self.diagnostics.add_log(f"Память: {top}")
            else:
                self.diagnostics.add_log("Память: ключевые слова не найдены")

        # Network информация
        net_eng = self.engines.get('network')
        if net_eng and net_eng.available:
            net_info = net_eng.get_info()
            if net_info:
                self.diagnostics.add_log(
                    f"Сеть: {net_info.get('connections', 0)} соединений, "
                    f"порты: {net_info.get('ports', [])}"
                )

    def _score(self, data):
        s = 0.0
        swc = sum(1 for st in data.seats if len(st.cards) >= 2)
        if swc >= 2: s += 0.4
        elif swc >= 1: s += 0.2
        if len(data.board) >= 3: s += 0.3
        elif len(data.board) >= 1: s += 0.1
        s += data.confidence * 0.3
        return min(s, 1.0)

    def _select(self):
        if not self.scores:
            self.active = self.engines['cv']
            self.fallback = self.engines['memory']
            self.diagnostics.add_log("Все методы провалились — fallback на CV")
        else:
            best = max(self.scores, key=self.scores.get)
            self.active = self.engines[best]
            others = [k for k in self.scores if k != best]
            self.fallback = self.engines[others[0]] if others else self.engines['cv']
            self.diagnostics.add_log(f"Выбран метод: {best} (score={self.scores[best]:.0%})")

        self.method_changed.emit(self.active.name)
        self.test_progress.emit(100, f"✅ {self.active.name}")
        self.status.emit(f"✅ Работает: {self.active.name}")

        self.phase = "running"
        self._timer = QTimer()
        self._timer.timeout.connect(self._poll)
        self._timer.start(300)

    def _poll(self):
        if not self.active:
            return

        try:
            data = self.active.capture()

            if data and len(data.seats) > 0:
                self.latest = data
                self.fail_counts[self.active.name] = 0

                # Первая раздача — проверяем качество
                if not self.first_hand_seen:
                    self.first_hand_seen = True
                    total = len(data.board) + sum(len(s.cards) for s in data.seats)
                    self.diagnostics.add_log(
                        f"ПЕРВАЯ РАЗДАЧА: {total} карт, "
                        f"метод={data.source}, conf={data.confidence:.0%}"
                    )

                    # Если качество низкое — сохраняем отчёт
                    if total < 4:
                        self.diagnostics.add_log(
                            f"НИЗКОЕ КАЧЕСТВО: только {total} карт. "
                            f"Создаю диагностический отчёт."
                        )
                        self._save_diagnostics()

                self.data_ready.emit(data)
                return

            # Нет данных
            self.fail_counts[self.active.name] += 1

            if self.fail_counts[self.active.name] > 20:
                self.diagnostics.add_log(
                    f"Метод {self.active.name} не даёт данных "
                    f"{self.fail_counts[self.active.name]} раз. Переключение."
                )
                self._switch()
                self.switch_count += 1

                # Если переключались 3+ раз — сохраняем отчёт
                if self.switch_count >= 3:
                    self._save_diagnostics()

        except Exception as e:
            self.diagnostics.add_log(f"Ошибка polling: {e}")
            self.fail_counts[self.active.name] += 1
            if self.fail_counts[self.active.name] > 10:
                self._switch()

    def _switch(self):
        if not self.fallback:
            self.fallback = self.engines['cv']

        old = self.active.name if self.active else "?"
        new = self.fallback.name

        self.active = self.fallback
        self.fallback = self.engines.get(old, self.engines['cv'])
        self.fail_counts = defaultdict(int)

        self.method_changed.emit(new)
        self.status.emit(f"🔄 Переключено: {new}")

    def _save_diagnostics(self):
        """Сохраняет диагностический отчёт на рабочий стол."""
        if self.diagnostics_saved:
            return

        try:
            self.diagnostics.add_log("Сохранение диагностического отчёта...")

            files = self.diagnostics.save_to_desktop()

            self.diagnostics_saved = True
            self.diagnostics.add_log("Отчёт сохранён")

            # Сигнал с путями
            self.diagnostics_ready.emit(files)

        except Exception as e:
            self.diagnostics.add_log(f"Ошибка сохранения отчёта: {e}")

    def force_save_diagnostics(self):
        """Принудительное сохранение отчёта (по кнопке)."""
        self.diagnostics_saved = False
        self._save_diagnostics()

    def stop(self):
        self.phase = "idle"
        if self._timer:
            self._timer.stop()
            self._timer = None

    def get_scores(self):
        return dict(self.scores)

    def get_diagnostics_log(self):
        return self.diagnostics.log_entries

# pppoker_client_final.py  (продолжение)

# ═══════════════════════════════════════════════════════════════
#  OVERLAY
# ═══════════════════════════════════════════════════════════════

class CardOverlay(QWidget):
    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setFixedSize(400, 360)
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(5)

        # Заголовок
        self.title = QLabel("🃏 PPPoker Viewer")
        self.title.setFont(QFont("Arial", 12, QFont.Bold))
        self.title.setStyleSheet(
            "color:white;background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            "stop:0 #e94560,stop:1 #c0392b);border-radius:5px;padding:5px;"
        )
        self.title.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.title)

        # Board
        bf = QFrame()
        bf.setStyleSheet("QFrame{background:rgba(39,174,96,120);border-radius:5px;}")
        bl = QHBoxLayout(bf)
        bl.setAlignment(Qt.AlignCenter)
        bl.setSpacing(3)

        bt = QLabel("Board:")
        bt.setStyleSheet("color:white;background:transparent;font-weight:bold;")
        bl.addWidget(bt)

        self.board_lbls = []
        for i in range(5):
            lb = QLabel("")
            lb.setFont(QFont("Arial", 17, QFont.Bold))
            lb.setFixedSize(44, 54)
            lb.setAlignment(Qt.AlignCenter)
            lb.setStyleSheet("color:white;background:rgba(0,0,0,70);border-radius:4px;")
            self.board_lbls.append(lb)
            bl.addWidget(lb)

        layout.addWidget(bf)

        # Игроки
        pf = QFrame()
        pf.setStyleSheet("QFrame{background:rgba(26,26,46,140);border-radius:5px;}")
        grid = QGridLayout(pf)
        grid.setSpacing(3)
        grid.setContentsMargins(5, 5, 5, 5)

        self.seats_w = {}
        for i in range(9):
            row, col = i % 5, i // 5
            fr = QFrame()
            fl = QVBoxLayout(fr)
            fl.setSpacing(1)
            fl.setContentsMargins(4, 3, 4, 3)

            nl = QLabel(f"S{i}")
            nl.setFont(QFont("Arial", 8, QFont.Bold))
            nl.setStyleSheet("color:#e94560;background:transparent;")
            fl.addWidget(nl)

            cl = QLabel("? ?")
            cl.setFont(QFont("Arial", 12, QFont.Bold))
            cl.setStyleSheet("color:white;background:transparent;")
            cl.setAlignment(Qt.AlignCenter)
            fl.addWidget(cl)

            grid.addWidget(fr, row, col)
            self.seats_w[i] = {'frame': fr, 'name': nl, 'cards': cl}

        layout.addWidget(pf)

        # Footer
        self.footer = QLabel("Ожидание...")
        self.footer.setFont(QFont("Consolas", 8))
        self.footer.setStyleSheet("color:#bdc3c7;background:transparent;")
        self.footer.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.footer)

        self.method_lbl = QLabel("Метод: —")
        self.method_lbl.setFont(QFont("Consolas", 7))
        self.method_lbl.setStyleSheet("color:#3498db;background:transparent;")
        self.method_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.method_lbl)

    def update_data(self, data: TableData):
        # Board
        for i, lb in enumerate(self.board_lbls):
            if i < len(data.board):
                c = data.board[i]
                lb.setText(c.display)
                color = "#e74c3c" if c.is_red else "#2ecc71"
                lb.setStyleSheet(
                    f"color:{color};background:rgba(0,0,0,90);border-radius:4px;"
                    f"font-size:17px;font-weight:bold;"
                )
            else:
                lb.setText("")
                lb.setStyleSheet(
                    "color:#555;background:rgba(0,0,0,40);"
                    "border-radius:4px;font-size:17px;"
                )

        # Игроки
        for i in range(9):
            w = self.seats_w[i]
            if i < len(data.seats):
                s = data.seats[i]
                w['frame'].show()
                w['name'].setText(f"{'▶' if s.is_hero else ' '}S{i}")
                w['cards'].setText(
                    " ".join(c.display for c in s.cards) if s.cards else "? ?"
                )
                if s.is_hero:
                    w['frame'].setStyleSheet(
                        "QFrame{background:rgba(30,80,30,170);"
                        "border-radius:4px;border:2px solid #2ecc71;}"
                    )
                    w['name'].setStyleSheet("color:#2ecc71;background:transparent;font-weight:bold;")
                    w['cards'].setStyleSheet("color:#2ecc71;background:transparent;font-weight:bold;font-size:12px;")
                else:
                    w['frame'].setStyleSheet(
                        "QFrame{background:rgba(26,26,46,140);"
                        "border-radius:4px;border:1px solid rgba(233,69,96,70);}"
                    )
                    w['name'].setStyleSheet("color:#e94560;background:transparent;font-weight:bold;")
                    w['cards'].setStyleSheet("color:white;background:transparent;font-weight:bold;font-size:12px;")
            else:
                w['frame'].hide()

        total = len(data.board) + sum(len(s.cards) for s in data.seats)
        self.footer.setText(
            f"{data.phase} | Карт: {total} | {data.confidence:.0%}"
        )

    def set_method(self, name):
        self.method_lbl.setText(f"Метод: {name}")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        g = QLinearGradient(0, 0, 0, self.height())
        g.setColorAt(0, QColor(10, 10, 30, 210))
        g.setColorAt(1, QColor(20, 20, 50, 235))
        p.setBrush(QBrush(g))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(self.rect(), 10, 10)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and hasattr(self, '_drag'):
            self.move(event.globalPos() - self._drag)
            event.accept()

# pppoker_client_final.py  (продолжение)

# ═══════════════════════════════════════════════════════════════
#  ГЛАВНОЕ ОКНО
# ═══════════════════════════════════════════════════════════════

class PPPokerClient(QMainWindow):

    def __init__(self):
        super().__init__()

        self.manager = CaptureManager()
        self.overlay = None
        self.is_running = False

        self._build_ui()
        self._connect()

        # Автозапуск
        QTimer.singleShot(500, self.on_start)

    def _build_ui(self):
        self.setWindowTitle("🃏 PPPoker Client")
        self.setMinimumSize(500, 620)
        self.setStyleSheet("""
            QMainWindow { background: #0f0f23; }
            QLabel { color: #ecf0f1; }
            QFrame { background: #1a1a2e; border-radius: 8px; border: 1px solid #2c3e50; }
            QPushButton {
                background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
                    stop:0 #e94560, stop:1 #c0392b);
                color: white; border: none; border-radius: 6px;
                padding: 10px 14px; font-weight: bold; font-size: 11px;
                min-height: 20px;
            }
            QPushButton:hover { background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
                    stop:0 #f5566e, stop:1 #d44a3f); }
            QPushButton:pressed { background: #a93226; }
            QPushButton:disabled { background: #2c2c3e; color: #666; }
            QTextEdit {
                background: #16213e; color: #bdc3c7;
                border: 1px solid #2c3e50; border-radius: 4px;
                font-family: Consolas; font-size: 10px; padding: 4px;
            }
            QProgressBar { background: #16213e; border: none; border-radius: 4px; height: 8px; }
            QProgressBar::chunk {
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                    stop:0 #e94560, stop:1 #f39c12);
                border-radius: 4px;
            }
            QCheckBox { color: #bdc3c7; font-size: 11px; spacing: 6px; }
            QCheckBox::indicator { width:16px; height:16px; border-radius:3px;
                border:1px solid #e94560; background:#16213e; }
            QCheckBox::indicator:checked { background: #e94560; }
        """)

        central = QWidget()
        self.setCentralWidget(central)
        main = QVBoxLayout(central)
        main.setContentsMargins(14, 14, 14, 14)
        main.setSpacing(10)

        # Заголовок
        hdr = QHBoxLayout()
        title = QLabel("🃏 PPPoker Client")
        title.setFont(QFont("Arial", 17, QFont.Bold))
        title.setStyleSheet("color: #e94560;")
        hdr.addWidget(title)

        hdr.addStretch()
        self.status_dot = QLabel("⬤")
        self.status_dot.setFont(QFont("Arial", 16))
        self.status_dot.setStyleSheet("color: #555;")
        hdr.addWidget(self.status_dot)
        main.addLayout(hdr)

        sub = QLabel("Карты противников в реальном времени")
        sub.setFont(QFont("Arial", 9))
        sub.setStyleSheet("color: #7f8c8d;")
        main.addWidget(sub)

        # Статус
        sf = QFrame()
        sfl = QVBoxLayout(sf)
        sfl.setContentsMargins(12, 10, 12, 10)
        sfl.setSpacing(6)

        self.status_label = QLabel("Готов к запуску")
        self.status_label.setFont(QFont("Consolas", 11, QFont.Bold))
        self.status_label.setStyleSheet("color: #f39c12;")
        sfl.addWidget(self.status_label)

        self.method_label = QLabel("Метод: не выбран")
        self.method_label.setFont(QFont("Consolas", 9))
        self.method_label.setStyleSheet("color: #3498db;")
        sfl.addWidget(self.method_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("Ожидание")
        sfl.addWidget(self.progress)

        main.addWidget(sf)

        # Кнопки
        cf = QFrame()
        cl = QVBoxLayout(cf)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        # Ряд 1: Запуск / Стоп
        r1 = QHBoxLayout()
        self.btn_start = QPushButton("▶  Запустить")
        self.btn_start.setMinimumHeight(40)
        self.btn_start.clicked.connect(self.on_start)
        r1.addWidget(self.btn_start)

        self.btn_stop = QPushButton("⏹  Остановить")
        self.btn_stop.setMinimumHeight(40)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.on_stop)
        r1.addWidget(self.btn_stop)
        cl.addLayout(r1)

        # Ряд 2: Overlay / Калибровка / Диагностика
        r2 = QHBoxLayout()

        self.btn_overlay = QPushButton("👁  Overlay")
        self.btn_overlay.setEnabled(False)
        self.btn_overlay.clicked.connect(self.on_toggle_overlay)
        r2.addWidget(self.btn_overlay)

        self.btn_calibrate = QPushButton("🔧  Калибровать")
        self.btn_calibrate.clicked.connect(self.on_calibrate)
        r2.addWidget(self.btn_calibrate)

        self.btn_diag = QPushButton("📋  Диагностика")
        self.btn_diag.clicked.connect(self.on_diagnostics)
        r2.addWidget(self.btn_diag)

        cl.addLayout(r2)

        # Ряд 3: Утилиты
        r3 = QHBoxLayout()

        self.btn_screenshot = QPushButton("📸  Скриншот")
        self.btn_screenshot.clicked.connect(self.on_screenshot)
        r3.addWidget(self.btn_screenshot)

        self.btn_export = QPushButton("💾  Экспорт")
        self.btn_export.clicked.connect(self.on_export)
        r3.addWidget(self.btn_export)

        cl.addLayout(r3)

        # Опции
        opts = QHBoxLayout()
        self.chk_overlay = QCheckBox("Overlay при запуске")
        self.chk_overlay.setChecked(True)
        opts.addWidget(self.chk_overlay)

        self.chk_autostart = QCheckBox("Автозапуск")
        self.chk_autostart.setChecked(True)
        opts.addWidget(self.chk_autostart)

        self.chk_debug = QCheckBox("Отладка")
        opts.addWidget(self.chk_debug)

        cl.addLayout(opts)
        main.addWidget(cf)

        # Табы
        tabs = QTabWidget()

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMinimumHeight(120)
        tabs.addTab(self.log_text, "📋 Лог")

        self.data_text = QTextEdit()
        self.data_text.setReadOnly(True)
        tabs.addTab(self.data_text, "🃏 Данные")

        self.methods_text = QTextEdit()
        self.methods_text.setReadOnly(True)
        tabs.addTab(self.methods_text, "📊 Методы")

        self.diag_text = QTextEdit()
        self.diag_text.setReadOnly(True)
        tabs.addTab(self.diag_text, "🔍 Диагностика")

        main.addWidget(tabs)

        footer = QLabel("PPPoker Client v1.0 | Auto-Diagnostics | Memory + CV + Network")
        footer.setFont(QFont("Arial", 7))
        footer.setStyleSheet("color: #444;")
        footer.setAlignment(Qt.AlignCenter)
        main.addWidget(footer)

    # ────────────────────────────────────────────────────────

    def _connect(self):
        self.manager.data_ready.connect(self._on_data)
        self.manager.status.connect(self._on_status)
        self.manager.method_changed.connect(self._on_method)
        self.manager.test_progress.connect(self._on_progress)
        self.manager.diagnostics_ready.connect(self._on_diagnostics_ready)

        self._data_timer = QTimer()
        self._data_timer.timeout.connect(self._refresh)
        self._data_timer.start(1000)

    # ────────────────────────────────────────────────────────
    #  КНОПКИ
    # ────────────────────────────────────────────────────────

    def on_start(self):
        if self.is_running:
            return

        self.log("═══ Запуск ═══")
        self.status_label.setText("⏳ Запуск...")
        self.status_label.setStyleSheet("color: #f39c12;")
        self.status_dot.setStyleSheet("color: #f39c12;")
        self.progress.setValue(5)
        self.progress.setFormat("Запуск...")

        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.is_running = True

        self.manager.start()
        self.log("Клиент запущен")

    def on_stop(self):
        self.log("═══ Остановка ═══")
        self.manager.stop()

        if self.overlay:
            self.overlay.hide()

        self.is_running = False
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_overlay.setEnabled(False)

        self.status_label.setText("⏹ Остановлено")
        self.status_label.setStyleSheet("color: #e74c3c;")
        self.status_dot.setStyleSheet("color: #e74c3c;")
        self.progress.setValue(0)
        self.progress.setFormat("Остановлено")

        self.log("Клиент остановлен")

    def on_toggle_overlay(self):
        if self.overlay is None:
            self.overlay = CardOverlay()
        if self.overlay.isVisible():
            self.overlay.hide()
            self.log("Overlay скрыт")
        else:
            self.overlay.show()
            self.log("Overlay показан")

    def on_calibrate(self):
        self.log("Калибровка...")
        cv_eng = self.manager.engines.get('cv')
        if cv_eng and cv_eng.sct:
            try:
                ss = cv_eng.sct.grab(cv_eng.sct.monitors[1])
                img = np.array(ss)
                if img.shape[2] == 4:
                    img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
                cv_eng._calibrate(img)
                self.log(f"  Стол: {cv_eng.table_rect}")
                self.log(f"  Карты: {cv_eng.card_w}x{cv_eng.card_h}")
                self.status_label.setText("✅ Калибровка завершена")
                self.status_label.setStyleSheet("color: #2ecc71;")
            except Exception as e:
                self.log(f"  Ошибка: {e}")
        else:
            self.log("  Сначала запустите клиент")

    def on_diagnostics(self):
        """Кнопка 📋 Диагностика — принудительное создание отчёта."""
        self.log("Создание диагностического отчёта...")

        # Собираем текущий лог
        for entry in self.manager.get_diagnostics_log():
            self.diag_text.append(entry)

        # Принудительно сохраняем
        self.manager.force_save_diagnostics()

        self.log("Отчёт создан. Проверьте рабочий стол.")
        self.status_label.setText("📋 Отчёт на рабочем столе")
        self.status_label.setStyleSheet("color: #2ecc71;")

    def on_screenshot(self):
        try:
            with mss.mss() as sct:
                ss = sct.grab(sct.monitors[1])
                img = np.array(ss)
                if img.shape[2] == 4:
                    img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
                filename = f"screenshot_{time.strftime('%Y%m%d_%H%M%S')}.png"
                _imwrite(filename, img)
                self.log(f"📸 {filename}")
                self.status_label.setText(f"📸 {filename}")
                self.status_label.setStyleSheet("color: #2ecc71;")
        except Exception as e:
            self.log(f"Ошибка: {e}")

    def on_export(self):
        data = self.manager.latest
        if data is None:
            self.log("Нет данных для экспорта")
            return
        try:
            export = {
                'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
                'source': data.source,
                'confidence': data.confidence,
                'phase': data.phase,
                'board': [c.display for c in data.board],
                'seats': [
                    {'seat': s.seat, 'cards': [c.display for c in s.cards], 'is_hero': s.is_hero}
                    for s in data.seats
                ]
            }
            filename = f"export_{time.strftime('%Y%m%d_%H%M%S')}.json"
            with open(filename, 'w', encoding='utf-8') as f:
                json.dump(export, f, indent=2, ensure_ascii=False)
            self.log(f"💾 {filename}")
            self.status_label.setText(f"💾 {filename}")
            self.status_label.setStyleSheet("color: #2ecc71;")
        except Exception as e:
            self.log(f"Ошибка экспорта: {e}")

    # ────────────────────────────────────────────────────────
    #  СИГНАЛЫ
    # ────────────────────────────────────────────────────────

    def _on_data(self, data: TableData):
        if self.overlay:
            self.overlay.update_data(data)
        total = len(data.board) + sum(len(s.cards) for s in data.seats)
        if total > 0:
            self.progress.setValue(min(100, 50 + total * 4))
            self.progress.setFormat(f"Карт: {total}")

    def _on_status(self, status: str):
        self.status_label.setText(status)
        if "✅" in status or "Работает" in status:
            self.status_label.setStyleSheet("color: #2ecc71;")
            self.status_dot.setStyleSheet("color: #2ecc71;")
            self.btn_overlay.setEnabled(True)
            if self.chk_overlay.isChecked() and self.overlay is None:
                self.overlay = CardOverlay()
                self.overlay.show()
        elif "❌" in status or "Ошибка" in status:
            self.status_label.setStyleSheet("color: #e74c3c;")
        elif "🔄" in status:
            self.status_label.setStyleSheet("color: #f39c12;")
        if self.chk_debug.isChecked():
            self.log(f"  [{status}]")

    def _on_method(self, name: str):
        self.method_label.setText(f"Метод: {name}")
        if self.overlay:
            self.overlay.set_method(name)
        self.log(f"Метод: {name}")

    def _on_progress(self, percent: int, message: str):
        self.progress.setValue(percent)
        self.progress.setFormat(message)

    def _on_diagnostics_ready(self, files: dict):
        """Отчёт сохранён — показываем путь."""
        self.log("═══ ДИАГНОСТИКА ═══")
        for key, path in files.items():
            self.log(f"  {key}: {path}")

        report_path = files.get('report', '')
        if report_path:
            self.diag_text.setText(
                f"Диагностический отчёт сохранён:\n{report_path}\n\n"
                f"Отправьте этот файл разработчику для доработки.\n\n"
                f"Файлы на рабочем столе:\n"
            )
            for key, path in files.items():
                self.diag_text.append(f"  {key}: {os.path.basename(path)}")

        self.status_label.setText("📋 Отчёт на рабочем столе")
        self.status_label.setStyleSheet("color: #2ecc71;")

        # Показываем диалог
        QMessageBox.information(
            self,
            "Диагностика",
            f"Диагностический отчёт сохранён на рабочий стол.\n\n"
            f"Отправьте файл PPPoker_Diagnostics_*.json\n"
            f"для анализа и доработки распознавания.\n\n"
            f"Файлов создано: {len(files)}"
        )

    def _refresh(self):
        data = self.manager.latest
        if data is None:
            self.data_text.setText("Нет данных. Нажмите ▶ Запустить.")
            return

        lines = [
            "=== Раздача ===",
            f"Источник: {data.source}",
            f"Фаза: {data.phase}",
            f"Уверенность: {data.confidence:.0%}",
            "",
            f"=== Board ({len(data.board)}) ===",
        ]
        for card in data.board:
            lines.append(f"  {card.display}")

        lines.append(f"\n=== Игроки ({len(data.seats)}) ===")
        for seat in data.seats:
            prefix = "▶" if seat.is_hero else " "
            cards = " ".join(c.display for c in seat.cards) if seat.cards else "? ?"
            lines.append(f"  {prefix} S{seat.seat}: {cards}")

        self.data_text.setText("\n".join(lines))

        scores = self.manager.get_scores()
        ml = ["=== Методы ===\n"]
        for name, score in sorted(scores.items(), key=lambda x: -x[1]):
            bar = "█" * int(score * 15) + "░" * (15 - int(score * 15))
            marker = " ← активный" if name == (self.manager.active.name if self.manager.active else "") else ""
            ml.append(f"  {name:<10} [{bar}] {score:.0%}{marker}")
        self.methods_text.setText("\n".join(ml))

    def log(self, message: str):
        ts = time.strftime("%H:%M:%S")
        self.log_text.append(f"[{ts}] {message}")

    def closeEvent(self, event):
        self.manager.stop()
        if self.overlay:
            self.overlay.close()
        event.accept()


# ═══════════════════════════════════════════════════════════════
#  ТОЧКА ВХОДА
# ═══════════════════════════════════════════════════════════════

def _fix_qt_plugin_path():
    """Явно указывает Qt5 путь к platform-плагинам.

    На Windows с кириллицей в имени пользователя (C:/Users/Евге/...)
    Qt не находит плагины сам и падает с «no Qt platform plugin could be
    initialized». Явный QT_QPA_PLATFORM_PLUGIN_PATH решает проблему.
    """
    if os.environ.get("QT_QPA_PLATFORM_PLUGIN_PATH"):
        if os.path.isdir(os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"]):
            return
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "PyQt5", "Qt5", "plugins"))
        candidates.append(os.path.join(meipass, "Qt5", "plugins"))
    try:
        import PyQt5
        candidates.append(os.path.join(os.path.dirname(PyQt5.__file__), "Qt5", "plugins"))
    except Exception:
        pass
    candidates.append(os.path.join(os.path.dirname(sys.executable), "Lib",
                                   "site-packages", "PyQt5", "Qt5", "plugins"))
    for root in candidates:
        platforms = os.path.join(root, "platforms")
        if os.path.isdir(platforms):
            os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = platforms
            os.environ["QT_PLUGIN_PATH"] = root
            return


if __name__ == '__main__':
    _fix_qt_plugin_path()

    app = QApplication(sys.argv)
    app.setApplicationName("PPPoker Client")

    client = PPPokerClient()
    client.show()

    sys.exit(app.exec_())