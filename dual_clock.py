import tkinter as tk
from tkinter import ttk
import time
import datetime
import ctypes
import os
import math

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg


def read_tsc_ticks():
    """Read CPU TSC via perf_counter (backed by QueryPerformanceCounter / CLOCK_MONOTONIC)."""
    return time.perf_counter()


class ClockSource:
    """Base for a resettable clock source."""

    def __init__(self, name):
        self.name = name
        self.offset = 0.0
        self._sync()

    def _sync(self):
        raise NotImplementedError

    def now(self):
        raise NotImplementedError

    def reset(self):
        self.offset = 0.0
        self._sync()


class RTCClock(ClockSource):
    """Clock driven by the OS real-time clock (time.time — backed by RTC / NTP)."""

    def __init__(self):
        self.ntp_enabled = True
        # free-running state used when NTP is off
        self._free_epoch_perf = time.perf_counter()
        self._free_epoch_real = time.time()
        self._free_drift = 0.0  # accumulated drift while NTP was off
        super().__init__("RTC")

    def _sync(self):
        self._base = time.time()

    def set_ntp(self, enabled):
        if enabled and not self.ntp_enabled:
            # turning NTP ON — keep current free-running time, let NTP correct gradually
            self.ntp_enabled = True
        elif not enabled and self.ntp_enabled:
            # turning NTP OFF — snapshot current time as free-running base
            self._free_epoch_perf = time.perf_counter()
            self._free_epoch_real = time.time() + self.offset
            self._free_drift = 0.0
            self.ntp_enabled = False

    def ntp_correct(self):
        """When NTP is on, smoothly steer offset toward 0 (system time)."""
        if self.ntp_enabled and abs(self.offset) > 1e-7:
            # slew ~5 % of remaining offset per tick
            self.offset *= 0.95

    def now(self):
        if self.ntp_enabled:
            return time.time() + self.offset
        else:
            # free-running: use perf_counter so time drifts naturally
            elapsed = time.perf_counter() - self._free_epoch_perf
            return self._free_epoch_real + elapsed + self._free_drift


class TSCClock(ClockSource):
    """Clock driven by CPU timestamp counter (time.perf_counter — backed by TSC / QPC)."""

    def __init__(self, speed=1.0):
        self.speed = speed
        super().__init__("TSC")

    def _sync(self):
        self._epoch_perf = read_tsc_ticks()
        self._epoch_real = time.time()

    def now(self):
        elapsed = (read_tsc_ticks() - self._epoch_perf) * self.speed
        return self._epoch_real + elapsed + self.offset


class DualClockApp:
    REFRESH_MS = 33  # ~30 fps

    def __init__(self, root):
        self.root = root
        self.root.title("RTC vs TSC — Dual Clock")
        self.root.configure(bg="#1e1e2e")
        self.root.resizable(False, False)

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Card.TLabelframe", background="#2b2b3d", foreground="#cdd6f4",
                         borderwidth=2, relief="groove")
        style.configure("Card.TLabelframe.Label", background="#2b2b3d", foreground="#cdd6f4",
                         font=("Segoe UI", 11, "bold"))
        style.configure("Drift.TLabelframe", background="#1e1e2e", foreground="#cdd6f4",
                         borderwidth=2, relief="groove")
        style.configure("Drift.TLabelframe.Label", background="#1e1e2e", foreground="#cdd6f4",
                         font=("Segoe UI", 11, "bold"))
        style.configure("TButton", font=("Segoe UI", 10), padding=6)
        style.configure("TScale", background="#1e1e2e")

        self.rtc = RTCClock()
        self.tsc = TSCClock(speed=1.0)

        self._history = []  # list of (timestamp, drift_ms)
        self._start = time.time()

        self.auto_sync_var = tk.BooleanVar(value=False)
        self.ntp_var = tk.BooleanVar(value=True)

        self._build_ui()
        self._tick()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        pad = dict(padx=12, pady=8)
        main = tk.Frame(self.root, bg="#1e1e2e")
        main.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # ---- RTC card ----
        rtc_f = ttk.LabelFrame(main, text=" ⏰  RTC (Real-Time Clock) ", style="Card.TLabelframe",
                                padding=15)
        rtc_f.grid(row=0, column=0, **pad, sticky="nsew")

        self.rtc_time = tk.Label(rtc_f, text="--:--:--.---", font=("Consolas", 30, "bold"),
                                  fg="#89b4fa", bg="#2b2b3d")
        self.rtc_time.pack()
        self.rtc_date = tk.Label(rtc_f, text="----/--/--", font=("Consolas", 13),
                                  fg="#a6adc8", bg="#2b2b3d")
        self.rtc_date.pack(pady=(4, 0))

        self.ntp_check = tk.Checkbutton(
            rtc_f, text="NTP коррекция", variable=self.ntp_var,
            command=self._on_ntp_toggle,
            font=("Segoe UI", 10), fg="#cdd6f4", bg="#2b2b3d",
            selectcolor="#45475a", activebackground="#2b2b3d", activeforeground="#cdd6f4")
        self.ntp_check.pack(pady=(8, 0))

        self.ntp_status = tk.Label(rtc_f, text="🌐 NTP: ВКЛ", font=("Consolas", 9),
                                   fg="#a6e3a1", bg="#2b2b3d")
        self.ntp_status.pack()

        # ---- TSC card ----
        tsc_f = ttk.LabelFrame(main, text=" 🔧  TSC (Time Stamp Counter) ", style="Card.TLabelframe",
                                padding=15)
        tsc_f.grid(row=0, column=1, **pad, sticky="nsew")

        self.tsc_time = tk.Label(tsc_f, text="--:--:--.---", font=("Consolas", 30, "bold"),
                                  fg="#a6e3a1", bg="#2b2b3d")
        self.tsc_time.pack()
        self.tsc_date = tk.Label(tsc_f, text="----/--/--", font=("Consolas", 13),
                                  fg="#a6adc8", bg="#2b2b3d")
        self.tsc_date.pack(pady=(4, 0))

        self.sync_check = tk.Checkbutton(
            tsc_f, text="Авто-синхронизация → RTC", variable=self.auto_sync_var,
            font=("Segoe UI", 10), fg="#cdd6f4", bg="#2b2b3d",
            selectcolor="#45475a", activebackground="#2b2b3d", activeforeground="#cdd6f4")
        self.sync_check.pack(pady=(8, 0))

        self.sync_status = tk.Label(tsc_f, text="🔗 Синхр: ВЫКЛ", font=("Consolas", 9),
                                    fg="#6c7086", bg="#2b2b3d")
        self.sync_status.pack()

        # ---- Drift panel ----
        drift_f = ttk.LabelFrame(main, text=" 📊  Drift Analysis ",
                                  style="Drift.TLabelframe", padding=15)
        drift_f.grid(row=1, column=0, columnspan=2, **pad, sticky="nsew")

        self.drift_value = tk.Label(drift_f, text="Δ = 0.000 ms", font=("Consolas", 22, "bold"),
                                     fg="#f9e2af", bg="#1e1e2e")
        self.drift_value.pack()

        self.drift_status = tk.Label(drift_f, text="⏳ Синхронизированы", font=("Segoe UI", 13),
                                      fg="#a6e3a1", bg="#1e1e2e")
        self.drift_status.pack(pady=(6, 0))

        self.drift_detail = tk.Label(drift_f, text="", font=("Consolas", 10),
                                      fg="#6c7086", bg="#1e1e2e")
        self.drift_detail.pack(pady=(4, 0))

        # ---- Speed slider (simulate TSC drift) ----
        speed_f = ttk.LabelFrame(main, text=" ⚙  TSC Speed Multiplier (simulate drift) ",
                                  style="Drift.TLabelframe", padding=10)
        speed_f.grid(row=2, column=0, columnspan=2, **pad, sticky="ew")

        slider_frame = tk.Frame(speed_f, bg="#1e1e2e")
        slider_frame.pack(fill=tk.X)

        tk.Label(slider_frame, text="0.9×", font=("Consolas", 9), fg="#6c7086",
                 bg="#1e1e2e").pack(side=tk.LEFT)

        self.speed_var = tk.DoubleVar(value=1.0)
        self.speed_slider = ttk.Scale(slider_frame, from_=0.9, to=1.1,
                                       variable=self.speed_var, orient=tk.HORIZONTAL,
                                       command=self._on_speed_change, style="TScale")
        self.speed_slider.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        tk.Label(slider_frame, text="1.1×", font=("Consolas", 9), fg="#6c7086",
                 bg="#1e1e2e").pack(side=tk.LEFT)

        self.speed_label = tk.Label(speed_f, text="1.000000×", font=("Consolas", 11),
                                     fg="#cdd6f4", bg="#1e1e2e")
        self.speed_label.pack(pady=(4, 0))

        # ---- Buttons ----
        btn_f = tk.Frame(main, bg="#1e1e2e")
        btn_f.grid(row=3, column=0, columnspan=2, pady=(6, 0))

        ttk.Button(btn_f, text="🔄 Сброс RTC", command=self._reset_rtc).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_f, text="🔄 Сброс TSC", command=self._reset_tsc).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_f, text="🔄 Сброс обоих", command=self._reset_both).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_f, text="🔗 Синхронизация TSC → RTC",
                   command=self._sync_tsc_to_rtc).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_f, text="📈 Гистограмма дрейфа",
                   command=self._open_histogram).pack(side=tk.LEFT, padx=4)

    # --------------------------------------------------------- clock logic
    def _format(self, ts):
        dt = datetime.datetime.fromtimestamp(ts)
        t = dt.strftime("%H:%M:%S") + f".{dt.microsecond // 1000:03d}"
        d = dt.strftime("%Y-%m-%d")
        return t, d

    def _tick(self):
        # NTP slew correction
        self.rtc.ntp_correct()

        # Auto-sync: steer TSC toward RTC each tick
        if self.auto_sync_var.get():
            diff = self.rtc.now() - self.tsc.now()
            self.tsc.offset += diff * 0.1  # smooth 10 % slew per tick

        rtc_ts = self.rtc.now()
        tsc_ts = self.tsc.now()

        rt, rd = self._format(rtc_ts)
        tt, td = self._format(tsc_ts)

        self.rtc_time.config(text=rt)
        self.rtc_date.config(text=rd)
        self.tsc_time.config(text=tt)
        self.tsc_date.config(text=td)

        drift_ms = (tsc_ts - rtc_ts) * 1000.0
        self._history.append((time.time() - self._start, drift_ms))
        if len(self._history) > 6000:
            self._history = self._history[-3000:]

        self.drift_value.config(text=f"Δ = {drift_ms:+.3f} ms")

        abs_d = abs(drift_ms)
        if abs_d < 1.0:
            self.drift_status.config(text="✅ Синхронизированы", fg="#a6e3a1")
        elif drift_ms > 0:
            self.drift_status.config(text=f"⏩ TSC спешит на {abs_d:.3f} ms", fg="#fab387")
        else:
            self.drift_status.config(text=f"⏪ TSC отстаёт на {abs_d:.3f} ms", fg="#f38ba8")

        elapsed = time.time() - self._start
        if elapsed > 0.5:
            rate = drift_ms / elapsed
            self.drift_detail.config(text=f"Дрейф: {rate:+.4f} ms/s  |  Прошло: {elapsed:.1f} s")
        else:
            self.drift_detail.config(text="Сбор данных…")

        # Update checkbox status labels
        if self.auto_sync_var.get():
            self.sync_status.config(text="🔗 Синхр: ВКЛ", fg="#a6e3a1")
        else:
            self.sync_status.config(text="🔗 Синхр: ВЫКЛ", fg="#6c7086")

        self.root.after(self.REFRESH_MS, self._tick)

    # ----------------------------------------------------------- controls
    def _on_ntp_toggle(self):
        enabled = self.ntp_var.get()
        self.rtc.set_ntp(enabled)
        if enabled:
            self.ntp_status.config(text="🌐 NTP: ВКЛ", fg="#a6e3a1")
        else:
            self.ntp_status.config(text="🌐 NTP: ВЫКЛ", fg="#f38ba8")
        self._restart_history()

    def _on_speed_change(self, _=None):
        new_speed = self.speed_var.get()
        # preserve current TSC time, change speed going forward
        tsc_now = self.tsc.now()
        self.tsc._epoch_perf = read_tsc_ticks()
        self.tsc._epoch_real = tsc_now - self.tsc.offset
        self.tsc.speed = new_speed
        self.speed_label.config(text=f"{new_speed:.6f}×")

    def _reset_rtc(self):
        self.rtc.reset()
        self._restart_history()

    def _reset_tsc(self):
        self.tsc = TSCClock(speed=self.speed_var.get())
        self._restart_history()

    def _reset_both(self):
        self.rtc.reset()
        self.tsc = TSCClock(speed=self.speed_var.get())
        self._restart_history()

    def _sync_tsc_to_rtc(self):
        diff = self.rtc.now() - self.tsc.now()
        self.tsc.offset += diff
        self._restart_history()

    # ---------------------------------------------------------- histogram
    def _open_histogram(self):
        win = tk.Toplevel(self.root)
        win.title("Гистограмма расхождения (TSC − RTC)")
        win.configure(bg="#1e1e2e")
        win.geometry("780x520")

        fig = Figure(figsize=(7.5, 4.5), dpi=100, facecolor="#1e1e2e")
        ax = fig.add_subplot(111)

        canvas = FigureCanvasTkAgg(fig, master=win)
        canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        info_label = tk.Label(win, text="", font=("Consolas", 10),
                              fg="#cdd6f4", bg="#1e1e2e")
        info_label.pack(pady=(0, 6))

        def refresh():
            if not win.winfo_exists():
                return

            ax.clear()

            drifts = [d for _, d in self._history]
            if len(drifts) < 2:
                ax.text(0.5, 0.5, "Недостаточно данных…",
                        ha="center", va="center", fontsize=14, color="#6c7086",
                        transform=ax.transAxes)
            else:
                n = len(drifts)
                bins = max(10, min(80, int(math.sqrt(n))))

                ax.hist(drifts, bins=bins, color="#89b4fa", edgecolor="#45475a",
                        alpha=0.85)

                mean_d = sum(drifts) / n
                ax.axvline(mean_d, color="#f9e2af", linewidth=2,
                           linestyle="--", label=f"Среднее: {mean_d:+.3f} ms")
                ax.axvline(0, color="#a6e3a1", linewidth=1,
                           linestyle=":", label="Ноль")

                std_d = (sum((x - mean_d) ** 2 for x in drifts) / n) ** 0.5
                min_d = min(drifts)
                max_d = max(drifts)

                ax.legend(fontsize=9, facecolor="#2b2b3d", edgecolor="#45475a",
                          labelcolor="#cdd6f4", loc="upper right")

                info_label.config(
                    text=f"Отсчётов: {n}  |  "
                         f"min: {min_d:+.3f}  max: {max_d:+.3f}  "
                         f"σ: {std_d:.3f} ms")

            ax.set_xlabel("Δ (TSC − RTC), ms", color="#cdd6f4", fontsize=10)
            ax.set_ylabel("Кол-во отсчётов", color="#cdd6f4", fontsize=10)
            ax.set_title("Распределение расхождения", color="#cdd6f4", fontsize=12)
            ax.set_facecolor("#2b2b3d")
            ax.tick_params(colors="#6c7086")
            for spine in ax.spines.values():
                spine.set_color("#45475a")

            fig.tight_layout()
            canvas.draw_idle()
            win.after(500, refresh)

        refresh()

    def _restart_history(self):
        self._history.clear()
        self._start = time.time()


if __name__ == "__main__":
    root = tk.Tk()
    app = DualClockApp(root)
    root.mainloop()
