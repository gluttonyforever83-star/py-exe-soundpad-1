#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SOUNDPAD v2 — саундпад с маршрутизацией в виртуальный кабель (VB-Cable),
микшированием микрофона, Bass Boost / Перегрузом и глобальными горячими клавишами.

Установка:
    pip install customtkinter sounddevice numpy soundfile keyboard

Опционально (если какой-то mp3 не читается через soundfile):
    pip install pydub   (+ ffmpeg в PATH)

Запуск:  python soundpad.py
(Если игра запущена от администратора — запускай скрипт тоже от администратора.)
"""

import json
import queue
import sys
import threading
import time
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox
import tkinter as tk

import numpy as np
import sounddevice as sd
import soundfile as sf
import customtkinter as ctk
import keyboard

# ----------------------------------------------------------------------------
# Константы
# ----------------------------------------------------------------------------
BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"

GRID = 4
SLOTS = GRID * GRID
DEFAULT_LABEL = "(по умолчанию)"
NONE_LABEL = "(не использовать)"

COLOR_EMPTY = "#26262b"
COLOR_EMPTY_HOVER = "#33333a"
COLOR_PLAYING = "#43e08a"

PALETTE = {
    "Синий": ("#2b5fa8", "#3774c9"),
    "Голубой": ("#1c7c93", "#2596b3"),
    "Зелёный": ("#2e7d4f", "#3a9a63"),
    "Жёлтый": ("#a8841f", "#c79c26"),
    "Оранжевый": ("#b8561e", "#d96a2a"),
    "Красный": ("#a83232", "#c94040"),
    "Розовый": ("#a8327f", "#c94099"),
    "Фиолетовый": ("#6a3ab0", "#8148d1"),
    "Серый": ("#4a4a52", "#5c5c66"),
}

PLAY_MODES = {
    "Перезапуск (повторное нажатие запускает заново)": "restart",
    "Наложение (звуки играют поверх друг друга)": "overlap",
    "Вкл/Выкл (повторное нажатие останавливает)": "toggle",
}

SLOT_KEYS = ("name", "path", "hotkey", "bass", "volume", "loop", "color")

HELP_TEXT = """КАК СДЕЛАТЬ, ЧТОБЫ ВСЕ ТЕБЯ СЛЫШАЛИ

1. Установи VB-Cable (vb-audio.com/Cable) и перезагрузи ПК.

2. В этой программе (вкладка «Устройства»):
   • Основной выход  →  CABLE Input (VB-Audio Virtual Cable)
   • Мой микрофон    →  твой настоящий микрофон
   • Включи «Слышать звуки самому» и выбери свои наушники.

3. В Discord / игре / Telegram / OBS:
   • Устройство ВВОДА (микрофон)  →  CABLE Output
   НЕ свой настоящий микрофон! Твой голос уже подмешивается сюда.

4. Настройки Discord (Голос и видео) — ОЧЕНЬ ВАЖНО:
   • Выключи «Шумоподавление» (Krisp / Standard) — оно вырезает звуки.
   • Выключи «Эхоподавление» и «Автоматическую регулировку усиления».
   • Выключи «Автоматическое определение чувствительности»
     и поставь порог чувствительности почти влево.
   • Режим ввода — «По голосу».

5. Нажми «Тест звука в кабель» — в настройках Discord индикатор
   ввода должен прыгать, а ты (с включённым мониторингом) услышишь бип.

6. Если у других тихо:
   • подними «Общая громкость» до 120–150%;
   • включи «Нормализовать громкость файлов»;
   • включи Bass Boost для нужных кнопок;
   • включи «Приглушать микрофон при звуках», чтобы голос не перебивал.

7. Если звука нет совсем:
   • Панель управления звуком Windows → Запись → CABLE Output →
     Свойства → Дополнительно: формат 48000 Гц, а «Исключительный режим»
     лучше отключить.
   • Нажми «Обновить устройства» после смены устройств в Windows.
   • Выбирай устройства с пометкой [WASAPI] — там меньше задержка.

ГОРЯЧИЕ КЛАВИШИ
Работают глобально, даже когда окно свёрнуто и ты в игре.
Правая кнопка мыши по кнопке — настройки слота (файл, бинд,
громкость, повтор, цвет, бас-буст). Бинды «Стоп» и «Мут микрофона»
задаются на вкладке «Бинды».
"""


def default_config():
    return {
        "out_device": DEFAULT_LABEL,
        "mic_device": NONE_LABEL,
        "mon_device": DEFAULT_LABEL,
        "monitor": False,
        "volume": 100,
        "mic_volume": 100,
        "mon_volume": 100,
        "bass": 0,
        "bass_global": False,
        "bass_freq": 250,
        "hardness": 4,
        "normalize": True,
        "play_mode": "restart",
        "mic_mute": False,
        "duck": False,
        "duck_amount": 60,
        "topmost": False,
        "stop_hotkey": "",
        "mute_hotkey": "",
        "slots": [new_slot() for _ in range(SLOTS)],
    }


def new_slot():
    return {"name": "", "path": "", "hotkey": "", "bass": False, "volume": 100, "loop": False, "color": "Синий"}


def load_config():
    cfg = default_config()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k, v in data.items():
            if k != "slots":
                cfg[k] = v
        for i, s in enumerate(data.get("slots", [])[:SLOTS]):
            if isinstance(s, dict):
                cfg["slots"][i].update({k: s[k] for k in SLOT_KEYS if k in s})
    except FileNotFoundError:
        pass
    except Exception as e:
        print("Не удалось прочитать config.json:", e)
    return cfg


# ----------------------------------------------------------------------------
# Загрузка звуков
# ----------------------------------------------------------------------------
def resample(x, sr_in, sr_out):
    if sr_in == sr_out or len(x) < 2:
        return x
    n_out = max(1, int(round(len(x) * sr_out / sr_in)))
    src = np.arange(len(x), dtype=np.float64)
    dst = np.linspace(0, len(x) - 1, n_out)
    out = np.empty((n_out, x.shape[1]), dtype=np.float32)
    for c in range(x.shape[1]):
        out[:, c] = np.interp(dst, src, x[:, c])
    return out


def read_audio(path):
    """Возвращает (float32 массив [N, ch], samplerate)."""
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return data, sr
    except Exception as first_error:
        try:
            from pydub import AudioSegment  # запасной вариант (нужен ffmpeg)
            seg = AudioSegment.from_file(str(path))
            arr = np.array(seg.get_array_of_samples()).astype(np.float32)
            arr /= float(1 << (8 * seg.sample_width - 1))
            arr = arr.reshape(-1, seg.channels)
            return arr, seg.frame_rate
        except Exception:
            raise first_error


def load_stereo(path, sr, normalize):
    data, file_sr = read_audio(path)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    data = resample(data, file_sr, sr)
    data = np.nan_to_num(data).astype(np.float32, copy=False)
    if normalize:
        peak = float(np.abs(data).max()) if data.size else 0.0
        if peak > 1e-4:
            data = data * (0.95 / peak)
    return np.ascontiguousarray(data, dtype=np.float32)


# ----------------------------------------------------------------------------
# Кольцевой буфер
# ----------------------------------------------------------------------------
class Ring:
    def __init__(self, channels, max_frames):
        self.ch = channels
        self.max = max_frames
        self.dq = deque()
        self.count = 0
        self.lock = threading.Lock()

    def push(self, a):
        with self.lock:
            self.dq.append(np.array(a, dtype=np.float32, copy=True))
            self.count += len(a)
            while self.count > self.max and self.dq:
                self.count -= len(self.dq.popleft())

    def pop(self, n):
        out = np.zeros((n, self.ch), dtype=np.float32)
        with self.lock:
            filled = 0
            while filled < n and self.dq:
                blk = self.dq[0]
                take = min(len(blk), n - filled)
                out[filled:filled + take] = blk[:take]
                if take == len(blk):
                    self.dq.popleft()
                else:
                    self.dq[0] = blk[take:]
                filled += take
                self.count -= take
        return out

    def clear(self):
        with self.lock:
            self.dq.clear()
            self.count = 0


class Voice:
    __slots__ = ("slot", "data", "pos", "bass", "vol", "loop")

    def __init__(self, slot, data, bass, vol=1.0, loop=False):
        self.slot = slot
        self.data = data
        self.pos = 0
        self.bass = bass
        self.vol = vol
        self.loop = loop


# ----------------------------------------------------------------------------
# Аудиодвижок
# ----------------------------------------------------------------------------
class AudioEngine:
    BLOCK = 1024

    def __init__(self):
        self.lock = threading.Lock()
        self.voices = []
        self.cache = {}  # path -> (sr, normalize, data)
        self.cache_lock = threading.Lock()
        self.sr = 44100

        # Настройки (меняются из UI)
        self.volume = 1.0
        self.mic_volume = 1.0
        self.mon_volume = 1.0
        self.bass_amount = 0.0      # 0.0 .. 5.0  (0% .. 500%)
        self.bass_global = False
        self.bass_freq = 250.0
        self.hardness = 4.0
        self.normalize = True
        self.mic_mute = False
        self.duck_on = False
        self.duck_amount = 0.6

        self.mic_enabled = False
        self.monitor_enabled = False

        self.out_stream = None
        self.mic_stream = None
        self.mon_stream = None
        self.out_ch = 2
        self.mon_ch = 2

        self.mic_ring = Ring(1, 1)
        self.mon_ring = Ring(2, 1)

        self.peak_out = 0.0
        self.peak_mic = 0.0
        self._duck = 1.0

    # ---------- потоки ----------
    def _extra(self, info):
        try:
            api = sd.query_hostapis(info["hostapi"])["name"]
            if "WASAPI" in api and hasattr(sd, "WasapiSettings"):
                return sd.WasapiSettings(auto_convert=True)
        except Exception:
            pass
        return None

    def close_streams(self):
        for name in ("out_stream", "mic_stream", "mon_stream"):
            s = getattr(self, name)
            if s is not None:
                try:
                    s.abort()
                except Exception:
                    pass
                try:
                    s.close()
                except Exception:
                    pass
                setattr(self, name, None)
        self.mic_enabled = False
        self.monitor_enabled = False

    def start(self, out_dev, mic_sel, mon_dev, monitor_on):
        """out_dev/mon_dev: индекс или None (по умолчанию). mic_sel: 'off' | None | индекс."""
        self.close_streams()
        errors = []

        try:
            info = sd.query_devices(out_dev, "output")
        except Exception as e:
            return [f"Выходное устройство недоступно: {e}"]

        new_sr = int(info["default_samplerate"])
        if new_sr != self.sr:
            self.stop_all()
            with self.cache_lock:
                self.cache.clear()
        self.sr = new_sr
        self.mic_ring = Ring(1, int(self.sr * 0.3))
        self.mon_ring = Ring(2, int(self.sr * 0.3))
        self.out_ch = 2 if info["max_output_channels"] >= 2 else 1

        # Микрофон
        if mic_sel != "off":
            try:
                minfo = sd.query_devices(mic_sel, "input")
                self.mic_stream = sd.InputStream(
                    samplerate=self.sr, device=mic_sel, channels=1, dtype="float32",
                    blocksize=self.BLOCK, latency="low", callback=self._in_cb,
                    extra_settings=self._extra(minfo))
                self.mic_stream.start()
                self.mic_enabled = True
            except Exception as e:
                self.mic_stream = None
                errors.append(f"Микрофон: {e}")

        # Основной выход
        try:
            self.out_stream = sd.OutputStream(
                samplerate=self.sr, device=out_dev, channels=self.out_ch, dtype="float32",
                blocksize=self.BLOCK, latency="low", callback=self._out_cb,
                extra_settings=self._extra(info))
            self.out_stream.start()
        except Exception as e:
            self.out_stream = None
            errors.append(f"Основной выход: {e}")

        # Мониторинг (наушники)
        if monitor_on:
            try:
                minfo = sd.query_devices(mon_dev, "output")
                self.mon_ch = 2 if minfo["max_output_channels"] >= 2 else 1
                self.mon_stream = sd.OutputStream(
                    samplerate=self.sr, device=mon_dev, channels=self.mon_ch, dtype="float32",
                    blocksize=self.BLOCK, latency="low", callback=self._mon_cb,
                    extra_settings=self._extra(minfo))
                self.monitor_enabled = True
                self.mon_stream.start()
            except Exception as e:
                self.monitor_enabled = False
                self.mon_stream = None
                errors.append(f"Наушники: {e}")
        return errors

    # ---------- колбэки ----------
    def _in_cb(self, indata, frames, time_info, status):
        try:
            self.mic_ring.push(indata[:, :1])
        except Exception:
            pass

    def _out_cb(self, outdata, frames, time_info, status):
        try:
            sfx = self._mix(frames)
            out = sfx.copy()

            # приглушение микрофона, пока играют звуки
            target = (1.0 - self.duck_amount) if (self.duck_on and self.voices) else 1.0
            self._duck += (target - self._duck) * 0.3

            if self.mic_enabled:
                mic = self.mic_ring.pop(frames)
                self.peak_mic = max(float(np.abs(mic).max()), self.peak_mic * 0.85)
                if not self.mic_mute:
                    out += mic * (self.mic_volume * self._duck)  # (n,1) -> на оба канала
            else:
                self.peak_mic *= 0.85

            if self.monitor_enabled:
                self.mon_ring.push(np.clip(sfx * self.mon_volume, -1.0, 1.0))

            np.nan_to_num(out, copy=False)
            np.clip(out, -1.0, 1.0, out=out)  # финальный лимитер — защита драйвера
            self.peak_out = max(float(np.abs(out).max()), self.peak_out * 0.85)

            if self.out_ch == 2:
                outdata[:] = out
            else:
                outdata[:, 0] = out.mean(axis=1)
        except Exception:
            outdata.fill(0)

    def _mon_cb(self, outdata, frames, time_info, status):
        try:
            if not self.monitor_enabled:
                outdata.fill(0)
                return
            out = self.mon_ring.pop(frames)
            if self.mon_ch == 2:
                outdata[:] = out
            else:
                outdata[:, 0] = out.mean(axis=1)
        except Exception:
            outdata.fill(0)

    # ---------- микширование и эффект ----------
    @staticmethod
    def _slice(v, start, length):
        """Кусок данных голоса с учётом зацикливания / нулевого паддинга."""
        total = len(v.data)
        if v.loop:
            idx = np.arange(start, start + length) % total
            return v.data.take(idx, axis=0)
        end = start + length
        if start >= 0:
            return v.data[start:end]
        return np.concatenate((np.zeros((-start, 2), np.float32), v.data[0:end]))

    def _effect(self, v, n, a):
        """Bass boost + гейн + жёсткий клиппинг. a = 0..5."""
        N = max(2, int(0.443 * self.sr / max(40.0, self.bass_freq)))  # boxcar-lowpass
        x = self._slice(v, v.pos, n)
        seg = self._slice(v, v.pos - (N - 1), n + N - 1)
        c = np.zeros((len(seg) + 1, 2), dtype=np.float64)
        np.cumsum(seg, axis=0, out=c[1:])
        low = ((c[N:] - c[:-N]) / N).astype(np.float32)           # низкие частоты
        y = (x + low * (a * 5.0)) * (1.0 + a * self.hardness)     # бас + общий гейн
        np.clip(y, -1.0, 1.0, out=y)                              # жёсткий клиппинг = хрип/перегруз
        return y

    def _mix(self, frames):
        mix = np.zeros((frames, 2), dtype=np.float32)
        amount = self.bass_amount
        glob = self.bass_global
        with self.lock:
            if not self.voices:
                return mix
            alive = []
            for v in self.voices:
                total = len(v.data)
                n = frames if v.loop else min(frames, total - v.pos)
                if n > 0 and total > 0:
                    if amount > 0 and (glob or v.bass):
                        seg = self._effect(v, n, amount)
                    else:
                        seg = self._slice(v, v.pos, n)
                    mix[:n] += seg * v.vol
                    v.pos += n
                    if v.loop:
                        v.pos %= total
                if v.loop or v.pos < total:
                    alive.append(v)
            self.voices = alive
        mix *= self.volume
        np.clip(mix, -1.0, 1.0, out=mix)
        return mix

    # ---------- управление звуками ----------
    def get_sound(self, path):
        sr, norm = self.sr, self.normalize
        with self.cache_lock:
            c = self.cache.get(path)
            if c is not None and c[0] == sr and c[1] == norm:
                return c[2]
        data = load_stereo(path, sr, norm)
        with self.cache_lock:
            self.cache[path] = (sr, norm, data)
        return data

    def is_cached(self, path):
        with self.cache_lock:
            c = self.cache.get(path)
            return c is not None and c[0] == self.sr and c[1] == self.normalize

    def clear_cache(self):
        with self.cache_lock:
            self.cache.clear()

    def play(self, slot, path, bass, vol=1.0, loop=False, mode="restart"):
        data = self.get_sound(path)
        if self.out_stream is None:
            raise RuntimeError("аудиопоток не запущен — проверь выбор устройств")
        with self.lock:
            if mode == "toggle" and any(v.slot == slot for v in self.voices):
                self.voices = [v for v in self.voices if v.slot != slot]
                return
            if mode != "overlap":
                self.voices = [v for v in self.voices if v.slot != slot]
            self.voices = self.voices + [Voice(slot, data, bass, vol, loop)]

    def play_test(self):
        """Громкий тест-сигнал (два бипа), чтобы проверить маршрут в кабель."""
        if self.out_stream is None:
            raise RuntimeError("аудиопоток не запущен")
        sr = self.sr
        parts = []
        for f in (660.0, 990.0):
            t = np.arange(int(sr * 0.28)) / sr
            sig = 0.7 * np.sin(2 * np.pi * f * t)
            fade = int(sr * 0.01)
            env = np.ones_like(sig)
            env[:fade] = np.linspace(0, 1, fade)
            env[-fade:] = np.linspace(1, 0, fade)
            parts.append(sig * env)
            parts.append(np.zeros(int(sr * 0.06)))
        mono = np.concatenate(parts).astype(np.float32)
        data = np.repeat(mono[:, None], 2, axis=1)
        with self.lock:
            self.voices = [v for v in self.voices if v.slot != -1] + [Voice(-1, data, False, 1.0, False)]

    def stop_all(self):
        with self.lock:
            self.voices = []
        self.mon_ring.clear()

    def active_slots(self):
        return {v.slot for v in self.voices}


# ----------------------------------------------------------------------------
# Диалог настройки слота (ПКМ)
# ----------------------------------------------------------------------------
class SlotDialog(ctk.CTkToplevel):
    def __init__(self, app, idx):
        super().__init__(app)
        self.app = app
        self.idx = idx
        slot = app.cfg["slots"][idx]

        self.title(f"Кнопка {idx + 1}")
        self.geometry("540x470")
        self.resizable(False, False)
        self.transient(app)

        self.name_var = tk.StringVar(value=slot["name"])
        self.path_var = tk.StringVar(value=slot["path"])
        self.hotkey_var = tk.StringVar(value=slot["hotkey"])
        self.bass_var = tk.BooleanVar(value=bool(slot["bass"]))
        self.loop_var = tk.BooleanVar(value=bool(slot["loop"]))
        self.color_var = tk.StringVar(value=slot["color"] if slot["color"] in PALETTE else "Синий")

        self.columnconfigure(1, weight=1)

        ctk.CTkLabel(self, text=f"Настройка кнопки {idx + 1}",
                     font=ctk.CTkFont(size=18, weight="bold")).grid(
            row=0, column=0, columnspan=3, padx=16, pady=(16, 8), sticky="w")

        ctk.CTkLabel(self, text="Название:").grid(row=1, column=0, padx=16, pady=8, sticky="w")
        ctk.CTkEntry(self, textvariable=self.name_var).grid(
            row=1, column=1, columnspan=2, padx=16, pady=8, sticky="ew")

        ctk.CTkLabel(self, text="Аудиофайл:").grid(row=2, column=0, padx=16, pady=8, sticky="w")
        ctk.CTkEntry(self, textvariable=self.path_var).grid(row=2, column=1, padx=(16, 6), pady=8, sticky="ew")
        ctk.CTkButton(self, text="Обзор…", width=80, command=self.browse).grid(
            row=2, column=2, padx=(0, 16), pady=8)

        ctk.CTkLabel(self, text="Горячая клавиша:").grid(row=3, column=0, padx=16, pady=8, sticky="w")
        ctk.CTkLabel(self, textvariable=self.hotkey_var, anchor="w").grid(
            row=3, column=1, padx=16, pady=8, sticky="ew")
        hk_btns = ctk.CTkFrame(self, fg_color="transparent")
        hk_btns.grid(row=3, column=2, padx=(0, 16), pady=8)
        self.rec_btn = ctk.CTkButton(hk_btns, text="Записать", width=80, command=self.record_hotkey)
        self.rec_btn.pack(side="left")
        ctk.CTkButton(hk_btns, text="✕", width=30, fg_color="#444", hover_color="#666",
                      command=lambda: self.hotkey_var.set("")).pack(side="left", padx=(4, 0))

        ctk.CTkLabel(self, text="Цвет кнопки:").grid(row=4, column=0, padx=16, pady=8, sticky="w")
        ctk.CTkOptionMenu(self, variable=self.color_var, values=list(PALETTE.keys()),
                          width=160).grid(row=4, column=1, padx=16, pady=8, sticky="w")

        self.vol_label = ctk.CTkLabel(self, text="")
        self.vol_label.grid(row=5, column=0, padx=16, pady=8, sticky="w")
        self.vol_slider = ctk.CTkSlider(self, from_=0, to=200, number_of_steps=200, command=self.on_vol)
        self.vol_slider.grid(row=5, column=1, columnspan=2, padx=16, pady=8, sticky="ew")
        self.vol_slider.set(slot["volume"])
        self.on_vol(slot["volume"])

        opts = ctk.CTkFrame(self, fg_color="transparent")
        opts.grid(row=6, column=0, columnspan=3, padx=16, pady=8, sticky="w")
        ctk.CTkCheckBox(opts, text="Бас-буст / перегруз для этой кнопки",
                        variable=self.bass_var).pack(anchor="w", pady=3)
        ctk.CTkCheckBox(opts, text="Зациклить (играет, пока не нажмёшь Стоп)",
                        variable=self.loop_var).pack(anchor="w", pady=3)

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.grid(row=7, column=0, columnspan=3, pady=(14, 14))
        ctk.CTkButton(btns, text="Сохранить", width=120, command=self.save).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Очистить кнопку", width=130, fg_color="#7a2b2b", hover_color="#9a3939",
                      command=self.clear_slot).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Отмена", width=100, fg_color="#444", hover_color="#666",
                      command=self.destroy).pack(side="left", padx=6)

        self.after(150, self._grab)

    def _grab(self):
        try:
            self.grab_set()
            self.focus_force()
        except Exception:
            pass

    def on_vol(self, v):
        self.vol_label.configure(text=f"Громкость кнопки: {int(float(v))}%")

    def browse(self):
        p = filedialog.askopenfilename(
            parent=self, title="Выбери аудиофайл",
            filetypes=[("Аудио", "*.mp3 *.wav *.ogg"), ("Все файлы", "*.*")])
        if p:
            self.path_var.set(p)
            if not self.name_var.get().strip():
                self.name_var.set(Path(p).stem)

    def record_hotkey(self):
        previous = self.app.cfg["slots"][self.idx]["hotkey"]
        self.rec_btn.configure(state="disabled", text="Жми…")
        self.hotkey_var.set("нажми сочетание (Esc — отмена)")

        def done(hk):
            try:
                self.hotkey_var.set(hk if hk else previous)
                self.rec_btn.configure(state="normal", text="Записать")
            except tk.TclError:
                pass

        self.app.capture_hotkey(done)

    def save(self):
        hk = self.hotkey_var.get().strip()
        if hk.startswith("нажми"):
            hk = ""
        slot = self.app.cfg["slots"][self.idx]
        slot.update(
            name=self.name_var.get().strip(),
            path=self.path_var.get().strip(),
            hotkey=hk,
            bass=bool(self.bass_var.get()),
            loop=bool(self.loop_var.get()),
            volume=int(self.vol_slider.get()),
            color=self.color_var.get(),
        )
        self.app.save_config()
        self.app.refresh_button(self.idx)
        self.app.register_hotkeys()
        self.app.preload_async()
        self.destroy()

    def clear_slot(self):
        self.app.cfg["slots"][self.idx] = new_slot()
        self.app.save_config()
        self.app.refresh_button(self.idx)
        self.app.register_hotkeys()
        self.destroy()


# ----------------------------------------------------------------------------
# Главное окно
# ----------------------------------------------------------------------------
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Soundpad")
        self.geometry("1280x820")
        self.minsize(1120, 720)

        self.cfg = load_config()
        self.engine = AudioEngine()
        self.ui_queue = queue.Queue()
        self.save_job = None
        self.capturing = False
        self.last_fire = {}
        self.active_prev = set()

        self.out_map, self.in_map = {}, {}
        self.buttons = []
        self.hk_buttons = {}

        self.apply_cfg_to_engine()
        self.attributes("-topmost", bool(self.cfg["topmost"]))

        self.build_ui()
        self.scan_devices()
        self.apply_audio()
        self.register_hotkeys()
        self.preload_async()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(30, self._poll)
        self.after(60, self._tick)

    # ---------- настройки -> движок ----------
    def apply_cfg_to_engine(self):
        c, e = self.cfg, self.engine
        e.volume = c["volume"] / 100.0
        e.mic_volume = c["mic_volume"] / 100.0
        e.mon_volume = c["mon_volume"] / 100.0
        e.bass_amount = c["bass"] / 100.0
        e.bass_global = bool(c["bass_global"])
        e.bass_freq = float(c["bass_freq"])
        e.hardness = float(c["hardness"])
        e.normalize = bool(c["normalize"])
        e.mic_mute = bool(c["mic_mute"])
        e.duck_on = bool(c["duck"])
        e.duck_amount = c["duck_amount"] / 100.0

    # ---------- очередь для вызовов из других потоков ----------
    def call_ui(self, fn):
        self.ui_queue.put(fn)

    def _poll(self):
        try:
            while True:
                fn = self.ui_queue.get_nowait()
                try:
                    fn()
                except Exception as e:
                    print("UI error:", e)
        except queue.Empty:
            pass
        self.after(30, self._poll)

    def _tick(self):
        """Индикаторы уровня и подсветка играющих кнопок."""
        try:
            po, pm = self.engine.peak_out, self.engine.peak_mic
            self.meter_out.set(min(1.0, po))
            self.meter_mic.set(min(1.0, pm))
            self.meter_out.configure(progress_color="#e0443a" if po >= 0.98 else "#43e08a")

            active = {s for s in self.engine.active_slots() if s >= 0}
            for i in active ^ self.active_prev:
                if 0 <= i < SLOTS:
                    if i in active:
                        self.buttons[i].configure(border_width=3, border_color=COLOR_PLAYING)
                    else:
                        self.buttons[i].configure(border_width=0)
            self.active_prev = active
        except Exception:
            pass
        self.after(60, self._tick)

    def set_status(self, text):
        self.call_ui(lambda: self.status.configure(text=text))

    # ---------- построение интерфейса ----------
    def build_ui(self):
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=0)
        self.rowconfigure(2, weight=1)

        # ----- шапка -----
        header = ctk.CTkFrame(self, corner_radius=12)
        header.grid(row=0, column=0, columnspan=2, padx=14, pady=(14, 6), sticky="ew")

        ctk.CTkLabel(header, text="🎛  SOUNDPAD", font=ctk.CTkFont(size=22, weight="bold")).pack(
            side="left", padx=(16, 20), pady=12)

        ctk.CTkButton(header, text="■  СТОП", width=130, height=42,
                      font=ctk.CTkFont(size=16, weight="bold"),
                      fg_color="#b3261e", hover_color="#d6342b", command=self.stop_all).pack(side="left", padx=6)

        self.mute_btn = ctk.CTkButton(header, text="", width=190, height=42,
                                      font=ctk.CTkFont(size=14, weight="bold"), command=self.toggle_mic_mute)
        self.mute_btn.pack(side="left", padx=6)
        self.update_mute_btn()

        ctk.CTkButton(header, text="🔔 Тест звука в кабель", width=190, height=42,
                      fg_color="#3a3a42", hover_color="#4c4c56", command=self.test_sound).pack(side="left", padx=6)

        meters = ctk.CTkFrame(header, fg_color="transparent")
        meters.pack(side="right", padx=16)
        ctk.CTkLabel(meters, text="Выход в кабель", font=ctk.CTkFont(size=11)).grid(row=0, column=0, sticky="w")
        self.meter_out = ctk.CTkProgressBar(meters, width=200, height=10, progress_color="#43e08a")
        self.meter_out.grid(row=0, column=1, padx=8, pady=2)
        self.meter_out.set(0)
        ctk.CTkLabel(meters, text="Микрофон", font=ctk.CTkFont(size=11)).grid(row=1, column=0, sticky="w")
        self.meter_mic = ctk.CTkProgressBar(meters, width=200, height=10, progress_color="#4aa3ff")
        self.meter_mic.grid(row=1, column=1, padx=8, pady=2)
        self.meter_mic.set(0)

        # ----- предупреждение про кабель -----
        self.banner = ctk.CTkLabel(
            self, text="", anchor="w", justify="left", wraplength=1150, fg_color="#5a3b12",
            text_color="#ffd9a0", corner_radius=8, padx=12, pady=8)
        self.banner.grid(row=1, column=0, columnspan=2, padx=14, pady=4, sticky="ew")
        self.banner.grid_remove()

        # ----- сетка кнопок -----
        pad = ctk.CTkFrame(self, corner_radius=12)
        pad.grid(row=2, column=0, padx=(14, 6), pady=6, sticky="nsew")
        for r in range(GRID):
            pad.rowconfigure(r, weight=1, uniform="r")
            pad.columnconfigure(r, weight=1, uniform="c")
        for i in range(SLOTS):
            btn = ctk.CTkButton(pad, text="", height=100, corner_radius=12, border_width=0,
                                font=ctk.CTkFont(size=14, weight="bold"),
                                command=lambda i=i: self.on_left_click(i))
            btn.grid(row=i // GRID, column=i % GRID, padx=6, pady=6, sticky="nsew")
            btn.bind("<Button-3>", lambda e, i=i: self.open_dialog(i))
            btn.bind("<Button-2>", lambda e, i=i: self.open_dialog(i))  # macOS
            self.buttons.append(btn)
            self.refresh_button(i)

        # ----- панель настроек -----
        tabs = ctk.CTkTabview(self, width=480)
        tabs.grid(row=2, column=1, padx=(6, 14), pady=6, sticky="ns")
        t_dev = tabs.add("Устройства")
        t_snd = tabs.add("Звук и эффекты")
        t_key = tabs.add("Бинды")
        t_help = tabs.add("Помощь")

        self.build_tab_devices(self.scrollable(t_dev))
        self.build_tab_sound(self.scrollable(t_snd))
        self.build_tab_keys(self.scrollable(t_key))
        self.build_tab_help(t_help)

        self.status = ctk.CTkLabel(self, text="", anchor="w", text_color="#aaaaaa")
        self.status.grid(row=3, column=0, columnspan=2, padx=18, pady=(2, 10), sticky="ew")

    # ----- вспомогательные виджеты -----
    @staticmethod
    def scrollable(tab):
        f = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        f.pack(fill="both", expand=True)
        return f

    @staticmethod
    def section(parent, text):
        ctk.CTkLabel(parent, text=text, anchor="w", font=ctk.CTkFont(size=14, weight="bold"),
                     text_color="#7fb4ff").pack(fill="x", padx=6, pady=(14, 2))

    @staticmethod
    def caption(parent, text):
        ctk.CTkLabel(parent, text=text, anchor="w", justify="left", wraplength=420,
                     text_color="#9a9aa2", font=ctk.CTkFont(size=12)).pack(fill="x", padx=8, pady=(2, 0))

    def make_slider(self, parent, title, lo, hi, init, unit, on_change, color=None):
        lbl = ctk.CTkLabel(parent, anchor="w")
        lbl.pack(fill="x", padx=8, pady=(8, 0))

        def cb(v):
            lbl.configure(text=f"{title}: {int(float(v))}{unit}")
            on_change(float(v))

        kw = {}
        if color:
            kw = dict(button_color=color, progress_color=color)
        s = ctk.CTkSlider(parent, from_=lo, to=hi, number_of_steps=int(hi - lo), command=cb, **kw)
        s.pack(fill="x", padx=8, pady=(2, 4))
        s.set(init)
        lbl.configure(text=f"{title}: {int(init)}{unit}")
        return s

    def setting(self, key, attr, scale=1.0):
        """Фабрика колбэков ползунка: пишет в конфиг и в движок."""
        def fn(v):
            self.cfg[key] = int(v)
            setattr(self.engine, attr, v * scale)
            self.schedule_save()
        return fn

    # ----- вкладка «Устройства» -----
    def build_tab_devices(self, p):
        self.out_var = tk.StringVar(value=self.cfg["out_device"])
        self.mic_var = tk.StringVar(value=self.cfg["mic_device"])
        self.mon_var_dev = tk.StringVar(value=self.cfg["mon_device"])
        self.mon_var = tk.BooleanVar(value=bool(self.cfg["monitor"]))

        self.section(p, "Маршрутизация")
        self.caption(p, "Основной выход — виртуальный кабель. Его слышат все в Discord/игре, "
                        "если там микрофоном выбран CABLE Output.")
        ctk.CTkLabel(p, text="Основной выход (VB-Cable CABLE Input):", anchor="w").pack(fill="x", padx=8, pady=(8, 0))
        self.out_menu = ctk.CTkOptionMenu(p, variable=self.out_var, values=[DEFAULT_LABEL],
                                          command=self.on_device_change, dynamic_resizing=False)
        self.out_menu.pack(fill="x", padx=8, pady=4)

        ctk.CTkLabel(p, text="Мой настоящий микрофон (подмешивается в кабель):", anchor="w").pack(
            fill="x", padx=8, pady=(8, 0))
        self.mic_menu = ctk.CTkOptionMenu(p, variable=self.mic_var, values=[NONE_LABEL],
                                          command=self.on_device_change, dynamic_resizing=False)
        self.mic_menu.pack(fill="x", padx=8, pady=4)

        self.section(p, "Мониторинг (чтобы слышать самому)")
        ctk.CTkCheckBox(p, text="Слышать звуки самому (в наушники)", variable=self.mon_var,
                        command=self.on_device_change).pack(anchor="w", padx=8, pady=6)
        ctk.CTkLabel(p, text="Мои наушники:", anchor="w").pack(fill="x", padx=8, pady=(4, 0))
        self.mon_menu = ctk.CTkOptionMenu(p, variable=self.mon_var_dev, values=[DEFAULT_LABEL],
                                          command=self.on_device_change, dynamic_resizing=False)
        self.mon_menu.pack(fill="x", padx=8, pady=4)
        self.make_slider(p, "Громкость в наушниках", 0, 200, self.cfg["mon_volume"], "%",
                         self.setting("mon_volume", "mon_volume", 0.01))

        ctk.CTkButton(p, text="⟳ Обновить список устройств", fg_color="#444", hover_color="#666",
                      command=self.refresh_devices).pack(fill="x", padx=8, pady=(12, 4))

        self.section(p, "Микрофон")
        self.make_slider(p, "Громкость микрофона", 0, 200, self.cfg["mic_volume"], "%",
                         self.setting("mic_volume", "mic_volume", 0.01))
        self.duck_var = tk.BooleanVar(value=bool(self.cfg["duck"]))
        ctk.CTkCheckBox(p, text="Приглушать микрофон, пока играют звуки", variable=self.duck_var,
                        command=self.on_duck).pack(anchor="w", padx=8, pady=(10, 2))
        self.make_slider(p, "Насколько приглушать", 0, 100, self.cfg["duck_amount"], "%",
                         self.setting("duck_amount", "duck_amount", 0.01))

        self.section(p, "Окно")
        self.topmost_var = tk.BooleanVar(value=bool(self.cfg["topmost"]))
        ctk.CTkCheckBox(p, text="Поверх всех окон", variable=self.topmost_var,
                        command=self.on_topmost).pack(anchor="w", padx=8, pady=6)

    # ----- вкладка «Звук и эффекты» -----
    def build_tab_sound(self, p):
        self.section(p, "Громкость")
        self.make_slider(p, "Общая громкость (в кабель)", 0, 200, self.cfg["volume"], "%",
                         self.setting("volume", "volume", 0.01))
        self.caption(p, "Выше 100% звук усиливается и может клиппить — для мемов это нормально.")

        self.norm_var = tk.BooleanVar(value=bool(self.cfg["normalize"]))
        ctk.CTkCheckBox(p, text="Нормализовать громкость файлов (все звуки одинаково громкие)",
                        variable=self.norm_var, command=self.on_normalize).pack(anchor="w", padx=8, pady=(12, 2))

        self.section(p, "Режим нажатия")
        self.mode_var = tk.StringVar(
            value=next((k for k, v in PLAY_MODES.items() if v == self.cfg["play_mode"]), list(PLAY_MODES)[0]))
        ctk.CTkOptionMenu(p, variable=self.mode_var, values=list(PLAY_MODES.keys()),
                          command=self.on_mode, dynamic_resizing=False).pack(fill="x", padx=8, pady=4)

        self.section(p, "Bass Boost / Перегруз (earrape)")
        self.make_slider(p, "Bass Boost / Перегруз", 0, 500, self.cfg["bass"], "%",
                         self.setting("bass", "bass_amount", 0.01), color="#c94040")
        self.bass_global_var = tk.BooleanVar(value=bool(self.cfg["bass_global"]))
        ctk.CTkCheckBox(p, text="Применять ко ВСЕМ звукам сразу", variable=self.bass_global_var,
                        command=self.on_bass_global).pack(anchor="w", padx=8, pady=(8, 2))
        self.caption(p, "Если галочка выключена, эффект применяется только к кнопкам с включённым "
                        "бас-бустом (ПКМ по кнопке).")
        self.make_slider(p, "Частота баса (до какой частоты усиливать)", 60, 500, self.cfg["bass_freq"], " Гц",
                         self.setting("bass_freq", "bass_freq"))
        self.make_slider(p, "Жёсткость перегруза (усиление перед клиппингом)", 1, 10, self.cfg["hardness"], "×",
                         self.setting("hardness", "hardness"))
        self.caption(p, "Эффект: низкие частоты задираются, затем сигнал жёстко обрезается (np.clip) — "
                        "получается грязный хрипящий перегруз. Выходной лимитер защищает драйвер.")

    # ----- вкладка «Бинды» -----
    def build_tab_keys(self, p):
        self.section(p, "Глобальные горячие клавиши")
        self.caption(p, "Работают даже когда окно свёрнуто и ты в игре. Нажми на кнопку, затем "
                        "нужное сочетание. Esc — отмена.")
        self.hk_row(p, "stop_hotkey", "Остановить все звуки")
        self.hk_row(p, "mute_hotkey", "Включить/выключить микрофон")
        self.section(p, "Бинды кнопок")
        self.caption(p, "Бинды для кнопок сетки задаются через правую кнопку мыши по нужной кнопке.")

    def hk_row(self, parent, key, title):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(row, text=title, anchor="w").pack(fill="x", padx=2)
        inner = ctk.CTkFrame(row, fg_color="transparent")
        inner.pack(fill="x")
        btn = ctk.CTkButton(inner, text="", fg_color="#3a3a42", hover_color="#4c4c56",
                            command=lambda: self.record_global_hotkey(key))
        btn.pack(side="left", fill="x", expand=True, pady=2)
        ctk.CTkButton(inner, text="✕", width=36, fg_color="#444", hover_color="#666",
                      command=lambda: self.clear_global_hotkey(key)).pack(side="left", padx=(6, 0))
        self.hk_buttons[key] = btn
        self.update_hk_text(key)

    def update_hk_text(self, key):
        hk = self.cfg.get(key, "")
        self.hk_buttons[key].configure(text=hk if hk else "не задан — нажми и выбери клавишу")

    # ----- вкладка «Помощь» -----
    def build_tab_help(self, tab):
        box = ctk.CTkTextbox(tab, wrap="word", font=ctk.CTkFont(size=13))
        box.pack(fill="both", expand=True)
        box.insert("1.0", HELP_TEXT)
        box.configure(state="disabled")

    # ---------- кнопки слотов ----------
    def slot_colors(self, i):
        s = self.cfg["slots"][i]
        if not s["path"]:
            return COLOR_EMPTY, COLOR_EMPTY_HOVER
        return PALETTE.get(s["color"], PALETTE["Синий"])

    def refresh_button(self, i):
        s = self.cfg["slots"][i]
        if s["path"]:
            name = s["name"] or Path(s["path"]).stem
            text = name if len(name) <= 22 else name[:21] + "…"
            if s["hotkey"]:
                text += f"\n[{s['hotkey']}]"
            flags = []
            if s["bass"]:
                flags.append("★BASS")
            if s["loop"]:
                flags.append("⟲")
            if s["volume"] != 100:
                flags.append(f"{s['volume']}%")
            if flags:
                text += "\n" + "  ".join(flags)
        else:
            text = f"{i + 1}\nПусто (ПКМ — настроить)"
        fg, hv = self.slot_colors(i)
        self.buttons[i].configure(text=text, fg_color=fg, hover_color=hv)

    def on_left_click(self, i):
        if not self.cfg["slots"][i]["path"]:
            self.open_dialog(i)
        else:
            self.play_slot(i)

    def open_dialog(self, i):
        SlotDialog(self, i)

    # ---------- воспроизведение ----------
    def play_slot(self, i):
        s = self.cfg["slots"][i]
        path = s["path"]
        if not path:
            return
        if not Path(path).exists():
            self.set_status(f"Кнопка {i + 1}: файл не найден — {path}")
            return
        mode = self.cfg["play_mode"]

        def worker():
            try:
                self.engine.play(i, path, bool(s["bass"]), s["volume"] / 100.0, bool(s["loop"]), mode)
            except Exception as e:
                self.set_status(f"Кнопка {i + 1}: ошибка воспроизведения — {e}")

        if self.engine.is_cached(path):
            worker()
        else:
            self.set_status(f"Загружаю {Path(path).name}…")
            threading.Thread(target=worker, daemon=True).start()

    def stop_all(self):
        self.engine.stop_all()

    def test_sound(self):
        try:
            self.engine.play_test()
            self.status.configure(text="Тест: два бипа ушли в кабель. Смотри индикатор ввода в Discord.")
        except Exception as e:
            self.status.configure(text=f"⚠ Тест не удался: {e}")

    def preload_async(self):
        paths = [s["path"] for s in self.cfg["slots"] if s["path"] and Path(s["path"]).exists()]

        def worker():
            for p in paths:
                try:
                    self.engine.get_sound(p)
                except Exception as e:
                    self.set_status(f"Не удалось прочитать {Path(p).name}: {e}")
        threading.Thread(target=worker, daemon=True).start()

    # ---------- микрофон ----------
    def update_mute_btn(self):
        if self.engine.mic_mute:
            self.mute_btn.configure(text="🔇 Микрофон: ВЫКЛ", fg_color="#7a2b2b", hover_color="#9a3939")
        else:
            self.mute_btn.configure(text="🎤 Микрофон: ВКЛ", fg_color="#2e7d4f", hover_color="#3a9a63")

    def toggle_mic_mute(self):
        self.engine.mic_mute = not self.engine.mic_mute
        self.cfg["mic_mute"] = self.engine.mic_mute
        self.update_mute_btn()
        self.save_config()

    # ---------- устройства ----------
    def scan_devices(self):
        self.out_map, self.in_map = {}, {}
        try:
            apis = sd.query_hostapis()
            for i, d in enumerate(sd.query_devices()):
                api = apis[d["hostapi"]]["name"].replace("Windows ", "")
                if "WDM-KS" in api:
                    continue
                label = f"{d['name']} [{api}]"
                if d["max_output_channels"] > 0:
                    lab = label if label not in self.out_map else f"{label} #{i}"
                    self.out_map[lab] = i
                if d["max_input_channels"] > 0:
                    lab = label if label not in self.in_map else f"{label} #{i}"
                    self.in_map[lab] = i
        except Exception as e:
            self.set_status(f"Ошибка получения списка устройств: {e}")

        out_labels = [DEFAULT_LABEL] + list(self.out_map.keys())
        in_labels = [NONE_LABEL, DEFAULT_LABEL] + list(self.in_map.keys())
        self.out_menu.configure(values=out_labels)
        self.mon_menu.configure(values=out_labels)
        self.mic_menu.configure(values=in_labels)

        first_run = not CONFIG_PATH.exists()
        if self.out_var.get() not in out_labels or (first_run and self.out_var.get() == DEFAULT_LABEL):
            self.out_var.set(self.auto_cable(self.out_map) or DEFAULT_LABEL)
        if self.mon_var_dev.get() not in out_labels:
            self.mon_var_dev.set(DEFAULT_LABEL)
        if self.mic_var.get() not in in_labels:
            self.mic_var.set(NONE_LABEL)
        if first_run and self.mic_var.get() == NONE_LABEL:
            self.mic_var.set(DEFAULT_LABEL)  # по умолчанию подмешиваем микрофон по умолчанию

    @staticmethod
    def auto_cable(out_map):
        cands = [l for l in out_map if "cable input" in l.lower()]
        for l in cands:
            if "WASAPI" in l:
                return l
        return cands[0] if cands else None

    def refresh_devices(self):
        self.engine.close_streams()
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
        self.scan_devices()
        self.apply_audio()

    def on_device_change(self, *_):
        self.save_config()
        self.apply_audio()

    def check_cable_banner(self):
        label = self.out_var.get().lower()
        if any(k in label for k in ("cable", "vb-audio", "voicemeeter", "virtual")):
            self.banner.grid_remove()
        else:
            self.banner.configure(
                text="⚠ Основной выход — не виртуальный кабель, поэтому другие тебя НЕ услышат. "
                     "Выбери «CABLE Input (VB-Audio Virtual Cable)», а в Discord/игре поставь "
                     "микрофон «CABLE Output». Подробности — на вкладке «Помощь».")
            self.banner.grid()

    def apply_audio(self):
        out_label = self.out_var.get()
        out_idx = None if out_label == DEFAULT_LABEL else self.out_map.get(out_label)

        mic_label = self.mic_var.get()
        if mic_label == NONE_LABEL:
            mic_sel = "off"
        elif mic_label == DEFAULT_LABEL:
            mic_sel = None
        else:
            mic_sel = self.in_map.get(mic_label, "off")

        mon_label = self.mon_var_dev.get()
        mon_idx = None if mon_label == DEFAULT_LABEL else self.out_map.get(mon_label)

        errors = self.engine.start(out_idx, mic_sel, mon_idx, bool(self.mon_var.get()))
        self.check_cable_banner()
        if errors:
            self.status.configure(text="⚠ " + " | ".join(errors))
        else:
            mic_txt = "микрофон в миксе" if self.engine.mic_enabled else "микрофон НЕ в миксе"
            mon_txt = "наушники включены" if self.engine.monitor_enabled else "наушники выключены"
            self.status.configure(text=f"Аудио запущено ({self.engine.sr} Гц): {mic_txt}, {mon_txt}")
        self.preload_async()

    # ---------- переключатели ----------
    def on_bass_global(self):
        self.engine.bass_global = bool(self.bass_global_var.get())
        self.cfg["bass_global"] = self.engine.bass_global
        self.save_config()

    def on_duck(self):
        self.engine.duck_on = bool(self.duck_var.get())
        self.cfg["duck"] = self.engine.duck_on
        self.save_config()

    def on_topmost(self):
        self.cfg["topmost"] = bool(self.topmost_var.get())
        self.attributes("-topmost", self.cfg["topmost"])
        self.save_config()

    def on_normalize(self):
        self.engine.normalize = bool(self.norm_var.get())
        self.cfg["normalize"] = self.engine.normalize
        self.engine.clear_cache()
        self.save_config()
        self.preload_async()

    def on_mode(self, label):
        self.cfg["play_mode"] = PLAY_MODES.get(label, "restart")
        self.save_config()

    # ---------- горячие клавиши ----------
    def _hk_fire(self, i):
        now = time.time()
        if now - self.last_fire.get(i, 0) < 0.15:  # защита от автоповтора клавиши
            return
        self.last_fire[i] = now
        self.play_slot(i)

    def _hk_stop(self):
        self.engine.stop_all()

    def _hk_mute(self):
        now = time.time()
        if now - self.last_fire.get("mute", 0) < 0.3:
            return
        self.last_fire["mute"] = now
        self.call_ui(self.toggle_mic_mute)

    def register_hotkeys(self):
        if self.capturing:
            return
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        errors = []
        for i, s in enumerate(self.cfg["slots"]):
            if s["hotkey"] and s["path"]:
                try:
                    keyboard.add_hotkey(s["hotkey"], self._hk_fire, args=(i,))
                except Exception as e:
                    errors.append(f"кнопка {i + 1} ({s['hotkey']}): {e}")
        for key, cb, title in (("stop_hotkey", self._hk_stop, "стоп"), ("mute_hotkey", self._hk_mute, "мут")):
            if self.cfg.get(key):
                try:
                    keyboard.add_hotkey(self.cfg[key], cb)
                except Exception as e:
                    errors.append(f"{title} ({self.cfg[key]}): {e}")
        if errors:
            self.status.configure(text="⚠ Бинды не зарегистрированы: " + "; ".join(errors))

    def capture_hotkey(self, on_done):
        """Записывает сочетание клавиш в фоне и вызывает on_done(строка | None)."""
        if self.capturing:
            return
        self.capturing = True
        try:
            keyboard.unhook_all_hotkeys()  # чтобы существующие бинды не срабатывали во время записи
        except Exception:
            pass

        def worker():
            hk = None
            try:
                hk = keyboard.read_hotkey(suppress=False)
            except Exception:
                hk = None

            def finish():
                self.capturing = False
                self.register_hotkeys()
                on_done(None if hk in (None, "", "esc") else hk)
            self.call_ui(finish)

        threading.Thread(target=worker, daemon=True).start()

    def record_global_hotkey(self, key):
        self.hk_buttons[key].configure(text="Нажми сочетание… (Esc — отмена)")

        def done(hk):
            if hk:
                self.cfg[key] = hk
                self.save_config()
                self.register_hotkeys()
            self.update_hk_text(key)

        self.capture_hotkey(done)

    def clear_global_hotkey(self, key):
        self.cfg[key] = ""
        self.save_config()
        self.register_hotkeys()
        self.update_hk_text(key)

    # ---------- сохранение ----------
    def schedule_save(self):
        if self.save_job is not None:
            try:
                self.after_cancel(self.save_job)
            except Exception:
                pass
        self.save_job = self.after(400, self.save_config)

    def save_config(self):
        self.save_job = None
        self.cfg["out_device"] = self.out_var.get()
        self.cfg["mic_device"] = self.mic_var.get()
        self.cfg["mon_device"] = self.mon_var_dev.get()
        self.cfg["monitor"] = bool(self.mon_var.get())
        try:
            tmp = CONFIG_PATH.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
            tmp.replace(CONFIG_PATH)
        except Exception as e:
            self.status.configure(text=f"⚠ Не удалось сохранить config.json: {e}")

    def on_close(self):
        self.save_config()
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        self.engine.close_streams()
        self.destroy()


if __name__ == "__main__":
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    try:
        App().mainloop()
    except Exception as exc:
        messagebox.showerror("Soundpad", f"Критическая ошибка: {exc}")
        raise
