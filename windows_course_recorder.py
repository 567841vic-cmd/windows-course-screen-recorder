# -*- coding: utf-8 -*-
"""
Windows 網路課程螢幕錄製工具

必要條件：
1. Windows 系統。
2. 已安裝 FFmpeg，且 ffmpeg.exe 可在 PATH 中執行。
3. 若要產生 .srt 字幕，建議另行安裝其中一個字幕套件：
   pip install faster-whisper
   或
   pip install openai-whisper

音訊來源：
- 預設以 WASAPI loopback 直接擷取電腦正在播放的聲音（含瀏覽器影片）。
- 也可選擇麥克風等錄音裝置，透過 FFmpeg DirectShow 錄音。

請只錄製你有權保存或備份的課程內容。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import importlib.util
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from datetime import datetime, timedelta

from windows_loopback import SystemAudioStream, list_output_devices


APP_TITLE = "Windows 課程串流螢幕錄製工具"
NO_AUDIO_LABEL = "不錄音 / 無音訊"
SYSTEM_AUDIO_LABEL = "電腦播放的聲音（建議，自動跟隨目前的喇叭或耳機）"
OUTPUT_LABEL_PREFIX = "電腦播放的聲音："
MICROPHONE_LABEL_PREFIX = "麥克風（只錄外部聲音）："

BEST_QUALITY = "最佳畫質（原始解析度）"

# height 為 None 代表不縮放；有 crf 者以固定品質編碼，video_kbps 只用於預估大小。
QUALITY_PRESETS = {
    "480p": {"height": 480, "video_kbps": 1400},
    "720p": {"height": 720, "video_kbps": 2800},
    "1080p": {"height": 1080, "video_kbps": 5500},
    BEST_QUALITY: {"height": None, "video_kbps": 12000, "crf": 17},
}

AUDIO_PRESETS = {
    "標準（128k）": {"kbps": 128},
    "高音質（192k）": {"kbps": 192},
    "最佳音質（320k）": {"kbps": 320},
}
DEFAULT_AUDIO_QUALITY = "高音質（192k）"

START_BUTTON_TEXT = "開始錄影"
SHUTDOWN_COUNTDOWN_SECONDS = 60
SCHEDULE_OVERLAY_SECONDS = 10
FORCE_STOP_SECONDS = 60

CREATE_NO_WINDOW = 0
if os.name == "nt":
    CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def add_course_recorder_package_path() -> None:
    candidates: list[Path] = []
    env_path = os.environ.get("COURSE_RECORDER_PACKAGES", "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(
        Path.home() / "Documents" / "Codex" / "tools" / "course-recorder-packages"
    )

    for path in candidates:
        if path.exists():
            text = str(path)
            if text not in sys.path:
                sys.path.insert(0, text)
            break


add_course_recorder_package_path()


def find_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    fallback = Path.home() / "Documents" / "Codex" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe"
    if fallback.exists():
        return str(fallback)
    return ""


def default_base_name() -> str:
    now = datetime.now()
    return f"{now:%Y-%m-%d-%S}-{now.microsecond // 1000:03d}"


def sanitize_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or default_base_name()


def format_bytes(num_bytes: float) -> str:
    if num_bytes < 1024:
        return f"{num_bytes:.0f} B"
    units = ["KB", "MB", "GB", "TB"]
    value = num_bytes / 1024
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def parse_datetime_value(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None

    now = datetime.now()
    full_formats = (
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M",
    )
    for fmt in full_formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass

    time_formats = ("%H:%M:%S", "%H:%M")
    for fmt in time_formats:
        try:
            parsed = datetime.strptime(text, fmt)
            candidate = datetime.combine(now.date(), parsed.time())
            if candidate <= now - timedelta(seconds=1):
                candidate += timedelta(days=1)
            return candidate
        except ValueError:
            pass

    raise ValueError("時間格式需為 YYYY-MM-DD HH:MM:SS，或只輸入 HH:MM / HH:MM:SS。")


def parse_time_parts(hours: str, minutes: str, seconds: str) -> int:
    """將時 / 分 / 秒欄位換算為秒數，空白視為 0。"""
    total = 0
    for text, factor in ((hours, 3600), (minutes, 60), (seconds, 1)):
        text = text.strip()
        if not text:
            continue
        if not (text.isascii() and text.isdigit()):
            raise ValueError("時、分、秒只能輸入 0 或正整數。")
        total += int(text) * factor
    if total > 7 * 24 * 3600:
        raise ValueError("時間長度不可超過 7 天。")
    return total


def resolve_start(now: datetime, start_dt: datetime | None, delay_seconds: int) -> datetime:
    """未到的排程開始時間優先；否則從現在起延遲 delay_seconds 秒。"""
    if start_dt and start_dt > now:
        return start_dt
    return now + timedelta(seconds=delay_seconds)


def resolve_stop(
    started_at: datetime, end_dt: datetime | None, duration_seconds: int
) -> datetime | None:
    """結束時間與錄製時長同時設定時，取較早者。"""
    candidates = []
    if end_dt:
        candidates.append(end_dt)
    if duration_seconds:
        candidates.append(started_at + timedelta(seconds=duration_seconds))
    return min(candidates) if candidates else None


def build_record_command(
    ffmpeg_path: str,
    quality: str,
    audio_quality: str,
    audio_device: str,
    duration_seconds: int,
    output_path: Path,
    system_audio_args: list[str] | None = None,
) -> list[str]:
    preset = QUALITY_PRESETS[quality]
    cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "info"]
    cmd += ["-thread_queue_size", "1024", "-f", "gdigrab", "-framerate", "30", "-i", "desktop"]
    has_audio = bool(system_audio_args or audio_device)
    if system_audio_args:
        cmd += ["-thread_queue_size", "1024", *system_audio_args]
    elif audio_device:
        cmd += ["-thread_queue_size", "1024", "-f", "dshow", "-i", f"audio={audio_device}"]

    cmd += ["-map", "0:v:0"]
    if has_audio:
        cmd += ["-map", "1:a:0"]

    if preset["height"] is None:
        # yuv420p 需要偶數寬高，最多裁掉一個像素，不重新縮放。
        cmd += ["-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2:0:0"]
    else:
        cmd += ["-vf", f"scale=-2:{preset['height']}"]

    cmd += ["-r", "30", "-c:v", "libx264", "-preset", "veryfast"]
    if "crf" in preset:
        cmd += ["-crf", str(preset["crf"])]
    else:
        kbps = preset["video_kbps"]
        cmd += ["-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.25)}k", "-bufsize", f"{kbps * 2}k"]
    cmd += ["-pix_fmt", "yuv420p"]

    if has_audio:
        kbps = AUDIO_PRESETS[audio_quality]["kbps"]
        cmd += ["-c:a", "aac", "-b:a", f"{kbps}k", "-ar", "48000", "-ac", "2"]
    else:
        cmd.append("-an")

    if duration_seconds:
        cmd += ["-t", str(duration_seconds)]
    # 不使用 +faststart：它會在停止時重寫整個檔案，長時間錄影會拖慢收尾。
    cmd.append(str(output_path))
    return cmd


def build_audio_sources(
    outputs: list[tuple[str, str]], microphones: list[str]
) -> dict[str, tuple[str, str]]:
    """建立「選單文字 → (種類, 裝置)」對照，明確區分播放聲音與麥克風。"""
    sources = {SYSTEM_AUDIO_LABEL: ("system", "")}
    for name, device_id in outputs:
        label = OUTPUT_LABEL_PREFIX + (name or "未命名裝置")
        number = 2
        while label in sources:
            label = f"{OUTPUT_LABEL_PREFIX}{name or '未命名裝置'} #{number}"
            number += 1
        sources[label] = ("system", device_id)
    for name in microphones:
        sources[MICROPHONE_LABEL_PREFIX + name] = ("microphone", name)
    sources[NO_AUDIO_LABEL] = ("none", "")
    return sources


def parse_input_start(line: str) -> float | None:
    """從 FFmpeg 的「Duration: N/A, start: 1798298659.94」取得第一格畫面的時間。"""
    match = re.search(r"Duration:.*\bstart: (\d{9,}\.\d+)", line)
    return float(match.group(1)) if match else None


def shutdown_windows() -> None:
    # /t 0 且不加 /f：不強制關閉有未儲存內容的程式。
    proc = subprocess.run(
        ["shutdown", "/s", "/t", "0"],
        capture_output=True,
        text=True,
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(detail or f"shutdown 回傳碼 {proc.returncode}")


def srt_timestamp(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    whole = int(seconds)
    millis = int(round((seconds - whole) * 1000))
    if millis >= 1000:
        whole += 1
        millis -= 1000
    h = whole // 3600
    m = (whole % 3600) // 60
    s = whole % 60
    return f"{h:02d}:{m:02d}:{s:02d},{millis:03d}"


def write_srt(segments: list[tuple[float, float, str]], srt_path: Path) -> None:
    lines: list[str] = []
    for index, (start, end, text) in enumerate(segments, start=1):
        clean_text = " ".join(str(text).split())
        if not clean_text:
            continue
        lines.append(str(index))
        lines.append(f"{srt_timestamp(start)} --> {srt_timestamp(end)}")
        lines.append(clean_text)
        lines.append("")
    srt_path.write_text("\n".join(lines), encoding="utf-8")


class PowerBlocker:
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_DISPLAY_REQUIRED = 0x00000002
    ES_AWAYMODE_REQUIRED = 0x00000040

    def __init__(self) -> None:
        self.enabled = False
        self.hwnd: int | None = None
        self._kernel32 = None
        self._user32 = None

    def _load(self) -> bool:
        if os.name != "nt":
            return False
        if self._kernel32 and self._user32:
            return True
        try:
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
            self._kernel32.SetThreadExecutionState.restype = wintypes.DWORD
            self._kernel32.SetProcessShutdownParameters.argtypes = [
                wintypes.DWORD,
                wintypes.DWORD,
            ]
            self._kernel32.SetProcessShutdownParameters.restype = wintypes.BOOL
            self._user32.ShutdownBlockReasonCreate.argtypes = [
                wintypes.HWND,
                wintypes.LPCWSTR,
            ]
            self._user32.ShutdownBlockReasonCreate.restype = wintypes.BOOL
            self._user32.ShutdownBlockReasonDestroy.argtypes = [wintypes.HWND]
            self._user32.ShutdownBlockReasonDestroy.restype = wintypes.BOOL
            return True
        except Exception:
            return False

    def enable(self, hwnd: int | None) -> None:
        if not self._load():
            return
        self.hwnd = hwnd
        flags = (
            self.ES_CONTINUOUS
            | self.ES_SYSTEM_REQUIRED
            | self.ES_DISPLAY_REQUIRED
            | self.ES_AWAYMODE_REQUIRED
        )
        self._kernel32.SetThreadExecutionState(flags)
        try:
            self._kernel32.SetProcessShutdownParameters(0x03FF, 0)
        except Exception:
            pass
        if hwnd:
            try:
                self._user32.ShutdownBlockReasonCreate(
                    wintypes.HWND(hwnd), "課程錄製中，暫時阻止關機。"
                )
            except Exception:
                pass
        self.enabled = True

    def pulse(self) -> None:
        if not self.enabled or not self._load():
            return
        flags = (
            self.ES_CONTINUOUS
            | self.ES_SYSTEM_REQUIRED
            | self.ES_DISPLAY_REQUIRED
            | self.ES_AWAYMODE_REQUIRED
        )
        self._kernel32.SetThreadExecutionState(flags)

    def disable(self) -> None:
        if not self.enabled or not self._load():
            return
        try:
            self._kernel32.SetThreadExecutionState(self.ES_CONTINUOUS)
        except Exception:
            pass
        if self.hwnd:
            try:
                self._user32.ShutdownBlockReasonDestroy(wintypes.HWND(self.hwnd))
            except Exception:
                pass
        self.enabled = False
        self.hwnd = None


class RecorderApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_TITLE)
        height = min(800, self.root.winfo_screenheight() - 90)
        self.root.geometry(f"780x{height}")
        self.root.minsize(720, 620)

        self.ffmpeg_path = find_ffmpeg()
        self.power_blocker = PowerBlocker()
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.ffmpeg_log: list[str] = []

        self.proc: subprocess.Popen[str] | None = None
        self.system_audio: SystemAudioStream | None = None
        self.audio_sources = build_audio_sources([], [])
        self.recording = False
        self.waiting_schedule = False
        self.stop_requested = False
        self.record_started_at: datetime | None = None
        self.scheduled_start: datetime | None = None
        self.scheduled_end: datetime | None = None
        self.active_config: dict | None = None
        self.overlay: tk.Toplevel | None = None
        self.overlay_dismissed = False
        self.overlay_var = tk.StringVar(value="")
        self.shutdown_dialog: tk.Toplevel | None = None
        self.shutdown_text_var = tk.StringVar(value="")

        output_dir = Path(__file__).resolve().parent
        self.output_dir_var = tk.StringVar(value=str(output_dir))
        self.auto_name_var = tk.BooleanVar(value=True)
        self.filename_var = tk.StringVar(value=default_base_name())
        self.quality_var = tk.StringVar(value="720p")
        self.audio_quality_var = tk.StringVar(value=DEFAULT_AUDIO_QUALITY)
        self.delay_vars = [tk.StringVar(value="0") for _ in range(3)]
        self.duration_vars = [tk.StringVar(value="0") for _ in range(3)]
        self.shutdown_var = tk.BooleanVar(value=False)
        self.mp4_var = tk.BooleanVar(value=True)
        self.mp3_var = tk.BooleanVar(value=False)
        self.srt_var = tk.BooleanVar(value=False)
        self.audio_var = tk.StringVar(value=SYSTEM_AUDIO_LABEL)
        self.start_time_var = tk.StringVar(value="")
        self.end_time_var = tk.StringVar(value="")
        self.minimize_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="待命")
        self.elapsed_var = tk.StringVar(value="錄製時間：00:00:00")
        self.estimate_var = tk.StringVar(value="預估匯出大小：0 B")
        self.awake_var = tk.StringVar(value="防黑屏 / 休眠 / 關機：未啟用")
        self.ffmpeg_var = tk.StringVar(
            value=self.ffmpeg_path if self.ffmpeg_path else "找不到 ffmpeg.exe"
        )

        self._build_ui()
        self._toggle_filename_mode()
        self._refresh_audio_devices(silent=True)
        self._ui_tick()
        self._log_tick()

    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 8}

        main = ttk.Frame(self.root)
        main.pack(fill="both", expand=True)

        file_frame = ttk.LabelFrame(main, text="匯出設定")
        file_frame.pack(fill="x", **pad)
        file_frame.columnconfigure(1, weight=1)

        ttk.Label(file_frame, text="輸出資料夾").grid(row=0, column=0, sticky="w", padx=8, pady=6)
        ttk.Entry(file_frame, textvariable=self.output_dir_var).grid(
            row=0, column=1, sticky="ew", padx=8, pady=6
        )
        ttk.Button(file_frame, text="選擇", command=self._choose_output_dir).grid(
            row=0, column=2, sticky="e", padx=8, pady=6
        )

        ttk.Checkbutton(
            file_frame,
            text="使用預設時間檔名 YYYY-MM-DD-SS-SSS",
            variable=self.auto_name_var,
            command=self._toggle_filename_mode,
        ).grid(row=1, column=0, sticky="w", padx=8, pady=6)
        self.filename_entry = ttk.Entry(file_frame, textvariable=self.filename_var)
        self.filename_entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=8, pady=6)

        format_frame = ttk.Frame(file_frame)
        format_frame.grid(row=2, column=0, columnspan=3, sticky="w", padx=8, pady=6)
        ttk.Label(format_frame, text="匯出格式").pack(side="left", padx=(0, 8))
        ttk.Checkbutton(format_frame, text=".mp4", variable=self.mp4_var).pack(side="left", padx=8)
        ttk.Checkbutton(format_frame, text=".mp3", variable=self.mp3_var).pack(side="left", padx=8)
        ttk.Checkbutton(format_frame, text=".srt", variable=self.srt_var).pack(side="left", padx=8)

        record_frame = ttk.LabelFrame(main, text="錄製設定")
        record_frame.pack(fill="x", **pad)
        record_frame.columnconfigure(1, weight=1)

        quality_frame = ttk.Frame(record_frame)
        quality_frame.grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=6)
        ttk.Label(quality_frame, text="錄製畫質").pack(side="left", padx=(0, 8))
        for quality in QUALITY_PRESETS:
            ttk.Radiobutton(
                quality_frame,
                text=quality,
                variable=self.quality_var,
                value=quality,
            ).pack(side="left", padx=8)

        audio_quality_frame = ttk.Frame(record_frame)
        audio_quality_frame.grid(row=3, column=0, columnspan=3, sticky="w", padx=8, pady=6)
        ttk.Label(audio_quality_frame, text="錄製音質").pack(side="left", padx=(0, 8))
        for audio_quality in AUDIO_PRESETS:
            ttk.Radiobutton(
                audio_quality_frame,
                text=audio_quality,
                variable=self.audio_quality_var,
                value=audio_quality,
            ).pack(side="left", padx=8)

        ttk.Label(record_frame, text="音訊來源").grid(row=1, column=0, sticky="w", padx=8, pady=6)
        self.audio_combo = ttk.Combobox(record_frame, textvariable=self.audio_var, state="readonly")
        # 避免滑鼠滾輪經過時不小心改到音訊來源。
        self.audio_combo.bind("<MouseWheel>", lambda _event: "break")
        self.audio_combo.grid(row=1, column=1, sticky="ew", padx=8, pady=6)
        ttk.Button(record_frame, text="重新偵測", command=self._refresh_audio_devices).grid(
            row=1, column=2, sticky="e", padx=8, pady=6
        )

        ttk.Label(record_frame, text="FFmpeg").grid(row=2, column=0, sticky="w", padx=8, pady=6)
        ttk.Entry(record_frame, textvariable=self.ffmpeg_var, state="readonly").grid(
            row=2, column=1, sticky="ew", padx=8, pady=6
        )
        ttk.Checkbutton(
            record_frame,
            text="開始錄製時最小化本視窗",
            variable=self.minimize_var,
        ).grid(row=2, column=2, sticky="w", padx=8, pady=6)

        schedule_frame = ttk.LabelFrame(main, text="時間設定（可留空或填 0）")
        schedule_frame.pack(fill="x", **pad)
        schedule_frame.columnconfigure(1, weight=1)
        schedule_frame.columnconfigure(3, weight=1)

        ttk.Label(schedule_frame, text="開始時間").grid(row=0, column=0, sticky="w", padx=8, pady=6)
        ttk.Entry(schedule_frame, textvariable=self.start_time_var).grid(
            row=0, column=1, sticky="ew", padx=8, pady=6
        )
        ttk.Label(schedule_frame, text="結束時間").grid(row=0, column=2, sticky="w", padx=8, pady=6)
        ttk.Entry(schedule_frame, textvariable=self.end_time_var).grid(
            row=0, column=3, sticky="ew", padx=8, pady=6
        )
        ttk.Label(
            schedule_frame,
            text="格式：YYYY-MM-DD HH:MM:SS；也可只輸入 HH:MM 或 HH:MM:SS。",
        ).grid(row=1, column=0, columnspan=4, sticky="w", padx=8, pady=(0, 6))
        self._build_time_fields(schedule_frame, 2, 0, "按下後延遲", self.delay_vars)
        self._build_time_fields(schedule_frame, 2, 2, "錄製時長", self.duration_vars)
        ttk.Label(
            schedule_frame,
            text="已設定未到的開始時間時，不套用延遲；時長 0 為不限。時長與結束時間並用時，以先到者為準。",
        ).grid(row=3, column=0, columnspan=4, sticky="w", padx=8, pady=(0, 6))
        ttk.Checkbutton(
            schedule_frame,
            text=f"錄完並匯出後自動關機（關機前倒數 {SHUTDOWN_COUNTDOWN_SECONDS} 秒，可取消）",
            variable=self.shutdown_var,
        ).grid(row=4, column=0, columnspan=4, sticky="w", padx=8, pady=(0, 6))

        status_frame = ttk.LabelFrame(main, text="狀態")
        status_frame.pack(fill="x", **pad)
        status_frame.columnconfigure(0, weight=1)
        ttk.Label(status_frame, textvariable=self.status_var).grid(
            row=0, column=0, sticky="w", padx=8, pady=4
        )
        ttk.Label(status_frame, textvariable=self.elapsed_var).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        ttk.Label(status_frame, textvariable=self.estimate_var).grid(
            row=2, column=0, sticky="w", padx=8, pady=4
        )
        ttk.Label(status_frame, textvariable=self.awake_var).grid(
            row=3, column=0, sticky="w", padx=8, pady=4
        )

        button_frame = ttk.Frame(main)
        button_frame.pack(fill="x", padx=12, pady=(8, 4))
        self.start_button = ttk.Button(button_frame, text=START_BUTTON_TEXT, command=self._start_or_schedule)
        self.start_button.pack(side="left", padx=(0, 8))
        self.stop_button = ttk.Button(button_frame, text="停止錄製", command=self._stop_recording, state="disabled")
        self.stop_button.pack(side="left", padx=8)
        ttk.Button(button_frame, text="開啟輸出資料夾", command=self._open_output_dir).pack(side="right")

        log_frame = ttk.LabelFrame(main, text="日誌")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(log_frame, height=8, wrap="word")
        self.log_text.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y", padx=(0, 8), pady=8)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self._log("工具已啟動。請確認 FFmpeg 與音訊來源設定。")

    def _build_time_fields(
        self, parent: ttk.LabelFrame, row: int, column: int, label: str, variables: list[tk.StringVar]
    ) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w", padx=8, pady=6)
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=column + 1, sticky="w", padx=8, pady=6)
        for variable, unit, limit in zip(variables, ("時", "分", "秒"), (99, 999, 999)):
            ttk.Spinbox(frame, from_=0, to=limit, width=4, textvariable=variable).pack(side="left")
            ttk.Label(frame, text=unit).pack(side="left", padx=(2, 8))

    def _choose_output_dir(self) -> None:
        selected = filedialog.askdirectory(initialdir=self.output_dir_var.get())
        if selected:
            self.output_dir_var.set(selected)

    def _open_output_dir(self) -> None:
        path = Path(self.output_dir_var.get()).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            messagebox.showinfo("輸出資料夾", str(path))

    def _toggle_filename_mode(self) -> None:
        if self.auto_name_var.get():
            self.filename_entry.configure(state="disabled")
            self.filename_var.set(default_base_name())
        else:
            self.filename_entry.configure(state="normal")

    def _refresh_audio_devices(self, silent: bool = False) -> None:
        if not self.ffmpeg_path:
            self._set_audio_sources([], [])
            if not silent:
                messagebox.showerror("FFmpeg", "找不到 ffmpeg.exe。請安裝 FFmpeg 並加入 PATH。")
            return

        outputs: list[tuple[str, str]] = []
        found: list[str] = []
        try:
            outputs = list_output_devices()
            self._log("偵測到播放裝置：" + ("、".join(name for name, _id in outputs) or "無"))
        except Exception as exc:
            self._log(f"無法列出播放裝置：{exc}")
        try:
            cmd = [
                self.ffmpeg_path,
                "-hide_banner",
                "-list_devices",
                "true",
                "-f",
                "dshow",
                "-i",
                "dummy",
            ]
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            output = (proc.stdout or "") + "\n" + (proc.stderr or "")
            for line in output.splitlines():
                match = re.search(r'"(.+?)"\s+\(audio\)', line)
                if match:
                    name = match.group(1).strip()
                    if name and name not in found:
                        found.append(name)
            self._log("偵測到麥克風：" + ("、".join(found) or "無"))
        except Exception as exc:
            if not silent:
                messagebox.showerror("音訊偵測失敗", str(exc))
        self._set_audio_sources(outputs, found)

    def _set_audio_sources(self, outputs: list[tuple[str, str]], microphones: list[str]) -> None:
        self.audio_sources = build_audio_sources(outputs, microphones)
        self.audio_combo["values"] = list(self.audio_sources)
        if self.audio_var.get() not in self.audio_sources:
            self.audio_var.set(SYSTEM_AUDIO_LABEL)

    def _selected_formats(self) -> set[str]:
        formats: set[str] = set()
        if self.mp4_var.get():
            formats.add("mp4")
        if self.mp3_var.get():
            formats.add("mp3")
        if self.srt_var.get():
            formats.add("srt")
        return formats

    def _validate_config(self) -> dict | None:
        if not self.ffmpeg_path:
            messagebox.showerror("FFmpeg", "找不到 ffmpeg.exe。請先安裝 FFmpeg 並加入 PATH。")
            return None

        formats = self._selected_formats()
        if not formats:
            messagebox.showerror("匯出格式", "請至少選擇一種匯出格式：.mp4、.mp3 或 .srt。")
            return None

        audio_label = self.audio_var.get()
        audio_kind, audio_device = self.audio_sources[audio_label]
        if ("mp3" in formats or "srt" in formats) and audio_kind == "none":
            messagebox.showerror("音訊來源", ".mp3 或 .srt 需要音訊來源，請選擇音訊來源。")
            return None

        try:
            start_dt = parse_datetime_value(self.start_time_var.get())
            end_dt = parse_datetime_value(self.end_time_var.get())
        except ValueError as exc:
            messagebox.showerror("排程時間格式錯誤", str(exc))
            return None

        try:
            delay_seconds = parse_time_parts(*(var.get() for var in self.delay_vars))
            duration_seconds = parse_time_parts(*(var.get() for var in self.duration_vars))
        except ValueError as exc:
            messagebox.showerror("延遲 / 時長格式錯誤", str(exc))
            return None

        planned_start = resolve_start(datetime.now(), start_dt, delay_seconds)
        if end_dt and end_dt <= planned_start:
            messagebox.showerror("排程時間", "結束時間必須晚於實際開始時間（含延遲）。")
            return None

        out_dir = Path(self.output_dir_var.get()).expanduser()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            messagebox.showerror("輸出資料夾", f"無法建立輸出資料夾：{exc}")
            return None

        base = default_base_name() if self.auto_name_var.get() else sanitize_filename(self.filename_var.get())
        paths = self._allocate_paths(out_dir, base, formats)

        if "srt" in formats and not self._has_srt_engine():
            self._log("提醒：目前未偵測到 faster-whisper 或 openai-whisper，錄製後無法自動轉寫字幕。")

        return {
            "formats": formats,
            "quality": self.quality_var.get(),
            "audio_quality": self.audio_quality_var.get(),
            "delay_seconds": delay_seconds,
            "duration_seconds": duration_seconds,
            "audio_label": audio_label,
            "audio_kind": audio_kind,
            "audio_device": audio_device,
            "start_dt": start_dt,
            "end_dt": end_dt,
            "out_dir": out_dir,
            "base": paths["base"],
            "mp4_path": paths["mp4"],
            "mp3_path": paths["mp3"],
            "srt_path": paths["srt"],
            "recording_mp4_path": paths["recording_mp4"],
            "temp_mp4": paths["temp_mp4"],
        }

    def _allocate_paths(self, out_dir: Path, base: str, formats: set[str]) -> dict:
        base = sanitize_filename(base)
        for index in range(1000):
            suffix = "" if index == 0 else f"_{index}"
            candidate = f"{base}{suffix}"
            mp4_path = out_dir / f"{candidate}.mp4"
            mp3_path = out_dir / f"{candidate}.mp3"
            srt_path = out_dir / f"{candidate}.srt"
            temp_mp4 = out_dir / f"{candidate}.recording.tmp.mp4"
            recording_mp4 = mp4_path if "mp4" in formats else temp_mp4
            candidate_paths = []
            if "mp4" in formats:
                candidate_paths.append(mp4_path)
            if "mp3" in formats:
                candidate_paths.append(mp3_path)
            if "srt" in formats:
                candidate_paths.append(srt_path)
            candidate_paths.append(temp_mp4)
            if not any(path.exists() for path in candidate_paths):
                return {
                    "base": candidate,
                    "mp4": mp4_path,
                    "mp3": mp3_path,
                    "srt": srt_path,
                    "recording_mp4": recording_mp4,
                    "temp_mp4": temp_mp4,
                }
        raise RuntimeError("無法建立唯一檔名，請更換檔名。")

    def _has_srt_engine(self) -> bool:
        return bool(
            importlib.util.find_spec("faster_whisper")
            or importlib.util.find_spec("whisper")
        )

    def _start_or_schedule(self) -> None:
        if self.waiting_schedule:
            self._cancel_waiting()
            return

        if self.recording:
            return

        config = self._validate_config()
        if not config:
            return

        self.active_config = config
        now = datetime.now()
        start_at = resolve_start(now, config["start_dt"], config["delay_seconds"])
        config["is_schedule"] = start_at == config["start_dt"]

        if start_at <= now:
            self._prepare_recording()
            return

        self.waiting_schedule = True
        self.scheduled_start = start_at
        self.overlay_dismissed = False
        self.start_button.configure(text="取消倒數 / 排程")
        self.stop_button.configure(state="disabled")
        # 等待期間也要防止休眠，否則時間到時電腦可能已睡著。
        self._enable_power_blocker()
        self.status_var.set(f"等待開始：{start_at:%Y-%m-%d %H:%M:%S}")
        self._log(f"將於 {start_at:%Y-%m-%d %H:%M:%S} 開始錄製。")
        self._countdown_tick()

    def _enable_power_blocker(self) -> None:
        self.power_blocker.enable(self.root.winfo_id())
        self.awake_var.set("防黑屏 / 休眠 / 關機：已啟用")

    def _disable_power_blocker(self) -> None:
        self.power_blocker.disable()
        self.awake_var.set("防黑屏 / 休眠 / 關機：未啟用")

    def _cancel_waiting(self) -> None:
        self.waiting_schedule = False
        self.scheduled_start = None
        self._close_overlay()
        self._disable_power_blocker()
        self._reset_after_export()
        self.status_var.set("已取消倒數 / 排程")
        self._log("倒數 / 排程已取消。")

    def _countdown_tick(self) -> None:
        if not self.waiting_schedule or not self.scheduled_start or not self.active_config:
            return
        remaining = (self.scheduled_start - datetime.now()).total_seconds()
        if remaining <= 0:
            self._log("時間到，開始錄製。")
            self._prepare_recording()
            return

        text = format_duration(math.ceil(remaining))
        self.elapsed_var.set(f"距離開始：{text}")
        show = not self.active_config["is_schedule"] or remaining <= SCHEDULE_OVERLAY_SECONDS
        if show and not self.overlay_dismissed:
            self.overlay_var.set(str(math.ceil(remaining)) if remaining <= 60 else text)
            if self.overlay is None:
                self._open_overlay()
        self.root.after(100, self._countdown_tick)

    def _open_overlay(self) -> None:
        window = tk.Toplevel(self.root)
        self.overlay = window
        window.title("即將開始錄影")
        window.configure(bg="#1f1f1f")
        window.attributes("-topmost", True)
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self._hide_overlay)
        tk.Label(
            window, text="即將開始錄影", bg="#1f1f1f", fg="white", font=("Microsoft JhengHei UI", 16)
        ).pack(pady=(16, 0))
        tk.Label(
            window,
            textvariable=self.overlay_var,
            bg="#1f1f1f",
            fg="#ff5252",
            width=8,
            font=("Segoe UI", 64, "bold"),
        ).pack(padx=24)
        buttons = tk.Frame(window, bg="#1f1f1f")
        buttons.pack(pady=(0, 16))
        ttk.Button(buttons, text="隱藏倒數", command=self._hide_overlay).pack(side="left", padx=6)
        ttk.Button(buttons, text="取消錄影", command=self._cancel_waiting).pack(side="left", padx=6)
        self._center_window(window)

    def _center_window(self, window: tk.Toplevel) -> None:
        window.update_idletasks()
        x = (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2
        y = (window.winfo_screenheight() - window.winfo_reqheight()) // 3
        window.geometry(f"+{x}+{y}")

    def _hide_overlay(self) -> None:
        self.overlay_dismissed = True
        self._close_overlay()

    def _close_overlay(self) -> None:
        if self.overlay is not None:
            self.overlay.destroy()
            self.overlay = None

    def _prepare_recording(self) -> None:
        """先收起倒數與主視窗，再啟動 FFmpeg，避免它們被錄進畫面。"""
        self.waiting_schedule = False
        self.scheduled_start = None
        self._close_overlay()
        self.start_button.configure(text=START_BUTTON_TEXT, state="disabled")
        self.status_var.set("正在啟動錄製")
        if self.minimize_var.get():
            self.root.iconify()
        self.root.after(300, self._start_recording_now)

    def _abort_start(self, message: str) -> None:
        self._disable_power_blocker()
        self._reset_after_export()
        self.root.deiconify()
        self.status_var.set("錄製失敗")
        self._log(f"啟動錄製失敗：{message}")
        messagebox.showerror("啟動錄製失敗", message)

    def _start_recording_now(self) -> None:
        if not self.active_config:
            return
        config = self.active_config

        if self.auto_name_var.get():
            allocated = self._allocate_paths(
                config["out_dir"], default_base_name(), config["formats"]
            )
            config.update(
                {
                    "base": allocated["base"],
                    "mp4_path": allocated["mp4"],
                    "mp3_path": allocated["mp3"],
                    "srt_path": allocated["srt"],
                    "recording_mp4_path": allocated["recording_mp4"],
                    "temp_mp4": allocated["temp_mp4"],
                }
            )
            self.filename_var.set(config["base"])

        self.ffmpeg_log = []
        self.system_audio = None
        if config["audio_kind"] == "system":
            stream = SystemAudioStream(self._log, config["audio_device"])
            try:
                stream.start()
            except Exception as exc:
                self._abort_start(f"無法擷取電腦播放的聲音：{exc}")
                return
            self.system_audio = stream

        cmd = build_record_command(
            self.ffmpeg_path,
            config["quality"],
            config["audio_quality"],
            config["audio_device"],
            config["duration_seconds"],
            config["recording_mp4_path"],
            self.system_audio.input_args() if self.system_audio else None,
        )

        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            if self.system_audio:
                self.system_audio.stop()
            self._abort_start(str(exc))
            return

        self.recording = True
        self.stop_requested = False
        self.record_started_at = datetime.now()
        self.scheduled_end = resolve_stop(
            self.record_started_at, config["end_dt"], config["duration_seconds"]
        )
        self.stop_button.configure(state="normal")
        if self.scheduled_end:
            self.status_var.set(f"錄製中，預計 {self.scheduled_end:%Y-%m-%d %H:%M:%S} 結束")
        else:
            self.status_var.set("錄製中")
        self._enable_power_blocker()
        self._log(f"錄製已開始。音訊來源：{config['audio_label']}")
        self._log("FFmpeg 指令：" + " ".join(self._quote_arg(arg) for arg in cmd))

        threading.Thread(target=self._drain_ffmpeg_log, daemon=True).start()
        threading.Thread(target=self._wait_for_recording_process, daemon=True).start()

    def _quote_arg(self, arg: str) -> str:
        if re.search(r"\s", arg):
            return f'"{arg}"'
        return arg

    def _drain_ffmpeg_log(self) -> None:
        proc = self.proc
        system_audio = self.system_audio
        if not proc or not proc.stderr:
            return
        try:
            for line in proc.stderr:
                line = line.strip()
                if system_audio:
                    video_start = parse_input_start(line)
                    if video_start is not None:
                        system_audio.set_video_start(video_start)
                if line:
                    self.ffmpeg_log.append(line)
                    if len(self.ffmpeg_log) > 300:
                        self.ffmpeg_log = self.ffmpeg_log[-300:]
                    if "error" in line.lower() or "failed" in line.lower():
                        self._log(line)
        except Exception:
            pass

    def _wait_for_recording_process(self) -> None:
        proc = self.proc
        if not proc:
            return
        returncode = proc.wait()
        self.root.after(0, lambda: self._recording_process_finished(returncode))

    def _recording_process_finished(self, returncode: int) -> None:
        was_recording = self.recording
        if self.system_audio:
            self.system_audio.stop()
            if returncode == 0 and not self.system_audio.heard_sound:
                self._log("提醒：錄製期間沒有偵測到任何播放聲音，請確認影片未靜音。")
            self.system_audio = None
        self.recording = False
        self.proc = None
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="disabled")

        if returncode != 0 and not self.stop_requested:
            self._disable_power_blocker()
            self._reset_after_export()
            self.root.deiconify()
            self.status_var.set("錄製失敗")
            tail = "\n".join(self.ffmpeg_log[-12:])
            self._log(f"錄製失敗，FFmpeg 回傳錯誤碼 {returncode}。")
            if self.shutdown_var.get():
                self._log("因錄製失敗，不執行自動關機。")
            messagebox.showerror("錄製失敗", f"FFmpeg 回傳錯誤碼 {returncode}\n\n{tail}")
            return

        if was_recording:
            if self.active_config:
                self.active_config["clean_exit"] = returncode == 0
            self.status_var.set("錄製結束，正在匯出")
            self._log("錄製已結束，開始後處理匯出。")
            threading.Thread(target=self._postprocess_worker, daemon=True).start()

    def _stop_recording(self) -> None:
        if not self.recording or not self.proc or self.stop_requested:
            return
        self.stop_requested = True
        self.status_var.set("正在停止錄製")
        self._log("正在停止錄製。")
        try:
            if self.proc.stdin:
                self.proc.stdin.write("q\n")
                self.proc.stdin.flush()
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass
        proc = self.proc
        self.root.after(FORCE_STOP_SECONDS * 1000, lambda: self._force_stop_if_needed(proc))

    def _force_stop_if_needed(self, proc: subprocess.Popen[str]) -> None:
        if proc.poll() is None:
            self._log("FFmpeg 未在預期時間內結束，改用強制停止。")
            try:
                proc.terminate()
            except Exception:
                pass

    def _postprocess_worker(self) -> None:
        config = self.active_config
        if not config:
            self.root.after(0, self._reset_after_export)
            return

        created: list[Path] = []
        errors: list[str] = []
        source_mp4: Path = config["recording_mp4_path"]
        formats: set[str] = config["formats"]
        audio_kbps = AUDIO_PRESETS[config["audio_quality"]]["kbps"]

        source_ok = source_mp4.exists() and source_mp4.stat().st_size > 0
        if not source_ok:
            errors.append("找不到錄製檔或檔案是空的。")
        elif not config.get("clean_exit", True):
            errors.append("FFmpeg 未正常結束，錄製檔可能不完整。")
        config["recording_ok"] = not errors

        if "mp4" in formats and source_mp4.exists():
            created.append(config["mp4_path"])

        if "mp3" in formats:
            self._set_status_threadsafe("正在匯出 .mp3")
            mp3_path: Path = config["mp3_path"]
            try:
                self._run_ffmpeg_postprocess(
                    [
                        "-y",
                        "-i",
                        str(source_mp4),
                        "-vn",
                        "-c:a",
                        "libmp3lame",
                        "-b:a",
                        f"{audio_kbps}k",
                        str(mp3_path),
                    ],
                    "MP3 匯出",
                )
                created.append(mp3_path)
            except Exception as exc:
                errors.append(f".mp3 匯出失敗：{exc}")

        if "srt" in formats:
            self._set_status_threadsafe("正在產生 .srt 字幕")
            srt_path: Path = config["srt_path"]
            try:
                self._create_srt_from_mp4(source_mp4, srt_path)
                created.append(srt_path)
            except Exception as exc:
                errors.append(f".srt 產生失敗：{exc}")

        if config["temp_mp4"] == source_mp4 and source_mp4.exists():
            if errors:
                self._log(f"後處理有錯誤，已保留暫存錄製檔：{source_mp4}")
                created.append(source_mp4)
            else:
                try:
                    source_mp4.unlink()
                except Exception:
                    pass

        self.root.after(0, lambda: self._export_finished(created, errors))

    def _run_ffmpeg_postprocess(self, args: list[str], label: str) -> None:
        cmd = [self.ffmpeg_path, "-hide_banner", "-loglevel", "error", *args]
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(detail or f"{label} 失敗，回傳碼 {proc.returncode}")

    def _create_srt_from_mp4(self, source_mp4: Path, srt_path: Path) -> None:
        if not self._has_srt_engine():
            raise RuntimeError("未安裝 faster-whisper 或 openai-whisper。")

        wav_path = source_mp4.with_name(source_mp4.stem + "._srt_audio.wav")
        try:
            self._run_ffmpeg_postprocess(
                [
                    "-y",
                    "-i",
                    str(source_mp4),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-f",
                    "wav",
                    str(wav_path),
                ],
                "字幕音訊抽取",
            )

            model_name = os.environ.get("WHISPER_MODEL", "base")
            if importlib.util.find_spec("faster_whisper"):
                from faster_whisper import WhisperModel  # type: ignore

                model = WhisperModel(model_name, device="auto", compute_type="int8")
                segments_iter, _info = model.transcribe(str(wav_path), vad_filter=True)
                segments = [
                    (float(seg.start), float(seg.end), str(seg.text))
                    for seg in segments_iter
                ]
                write_srt(segments, srt_path)
                return

            if importlib.util.find_spec("whisper"):
                import whisper  # type: ignore

                model = whisper.load_model(model_name)
                result = model.transcribe(str(wav_path), fp16=False)
                segments = [
                    (
                        float(seg.get("start", 0.0)),
                        float(seg.get("end", 0.0)),
                        str(seg.get("text", "")),
                    )
                    for seg in result.get("segments", [])
                ]
                write_srt(segments, srt_path)
                return

            raise RuntimeError("找不到可用字幕引擎。")
        finally:
            try:
                if wav_path.exists():
                    wav_path.unlink()
            except Exception:
                pass

    def _export_finished(self, created: list[Path], errors: list[str]) -> None:
        recording_ok = bool(self.active_config and self.active_config.get("recording_ok"))
        if errors:
            self.status_var.set("匯出完成，但有錯誤")
            for error in errors:
                self._log(error)
        else:
            self.status_var.set("匯出完成")
            self._log("匯出完成。")

        if created:
            self._log("已建立檔案：")
            for path in created:
                self._log(f"  {path}")

        self._reset_after_export()

        # 影片已完整保存時才關機；字幕或 mp3 失敗會保留錄製檔，不阻擋關機。
        if self.shutdown_var.get() and recording_ok:
            self._begin_shutdown_countdown(errors)
            return

        self._disable_power_blocker()
        if self.shutdown_var.get():
            self._log("錄製檔可能不完整，不執行自動關機。")
        if errors:
            messagebox.showwarning("匯出完成但有錯誤", "\n".join(errors))

    def _begin_shutdown_countdown(self, errors: list[str]) -> None:
        self.start_button.configure(state="disabled")
        self._log(f"將在 {SHUTDOWN_COUNTDOWN_SECONDS} 秒後自動關機，可按「取消關機」中止。")
        window = tk.Toplevel(self.root)
        self.shutdown_dialog = window
        window.title("即將自動關機")
        window.attributes("-topmost", True)
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self._cancel_shutdown)
        ttk.Label(
            window, textvariable=self.shutdown_text_var, font=("Microsoft JhengHei UI", 16)
        ).pack(padx=32, pady=(24, 8))
        note = "請先儲存其他程式中的工作。"
        if errors:
            note += "\n\n部分匯出失敗：\n" + "\n".join(error[:300] for error in errors)
        ttk.Label(window, text=note, wraplength=420).pack(padx=32, pady=8)
        ttk.Button(window, text="取消關機", command=self._cancel_shutdown).pack(pady=(8, 24))
        self._shutdown_tick(datetime.now() + timedelta(seconds=SHUTDOWN_COUNTDOWN_SECONDS))
        self._center_window(window)

    def _shutdown_tick(self, deadline: datetime) -> None:
        if self.shutdown_dialog is None:
            return
        remaining = math.ceil((deadline - datetime.now()).total_seconds())
        if remaining > 0:
            self.shutdown_text_var.set(f"錄影已完成，{remaining} 秒後關機")
            self.root.after(200, lambda: self._shutdown_tick(deadline))
            return

        self._close_shutdown_dialog()
        self._log("執行自動關機。")
        try:
            shutdown_windows()
        except Exception as exc:
            self._log(f"自動關機失敗：{exc}")
            messagebox.showerror("自動關機失敗", str(exc))

    def _close_shutdown_dialog(self) -> None:
        if self.shutdown_dialog is not None:
            self.shutdown_dialog.destroy()
            self.shutdown_dialog = None
        # 必須先解除關機阻擋，否則本程式會擋住自己的關機。
        self._disable_power_blocker()
        self.start_button.configure(state="normal")

    def _cancel_shutdown(self) -> None:
        self._close_shutdown_dialog()
        self.status_var.set("匯出完成，已取消自動關機")
        self._log("已取消自動關機。")

    def _reset_after_export(self) -> None:
        self.start_button.configure(text=START_BUTTON_TEXT, state="normal")
        self.stop_button.configure(state="disabled")
        self.stop_requested = False
        self.active_config = None
        self.scheduled_end = None
        if self.auto_name_var.get():
            self.filename_var.set(default_base_name())

    def _set_status_threadsafe(self, text: str) -> None:
        self.root.after(0, lambda: self.status_var.set(text))
        self._log(text)

    def _estimate_export_bytes(self, seconds: float) -> tuple[float, float]:
        if not self.active_config:
            formats = self._selected_formats()
            quality = self.quality_var.get()
            audio_quality = self.audio_quality_var.get()
            audio_enabled = self.audio_var.get().strip() != NO_AUDIO_LABEL
        else:
            formats = self.active_config["formats"]
            quality = self.active_config["quality"]
            audio_quality = self.active_config["audio_quality"]
            audio_enabled = self.active_config["audio_kind"] != "none"

        preset = QUALITY_PRESETS[quality]
        mp3_kbps = AUDIO_PRESETS[audio_quality]["kbps"] if audio_enabled else 0
        mp4_kbps = preset["video_kbps"] + mp3_kbps
        srt_bytes_per_second = 45

        export_bytes = 0.0
        if "mp4" in formats:
            export_bytes += mp4_kbps * 1000 / 8 * seconds
        if "mp3" in formats:
            export_bytes += mp3_kbps * 1000 / 8 * seconds
        if "srt" in formats:
            export_bytes += max(512, srt_bytes_per_second * seconds)

        temp_bytes = 0.0
        if "mp4" not in formats and ("mp3" in formats or "srt" in formats):
            temp_bytes = mp4_kbps * 1000 / 8 * seconds

        return export_bytes, temp_bytes

    def _update_estimate(self, label: str, seconds: float) -> None:
        export_bytes, temp_bytes = self._estimate_export_bytes(seconds)
        text = f"{label}：{format_bytes(export_bytes)}"
        if temp_bytes:
            text += f"；暫存錄製檔：約 {format_bytes(temp_bytes)}"
        quality = self.active_config["quality"] if self.active_config else self.quality_var.get()
        if quality == BEST_QUALITY:
            text += "（最佳畫質依畫面內容變動）"
        self.estimate_var.set(text)

    def _ui_tick(self) -> None:
        now = datetime.now()

        if self.recording and self.record_started_at:
            elapsed = (now - self.record_started_at).total_seconds()
            text = f"錄製時間：{format_duration(elapsed)}"
            if self.scheduled_end:
                left = (self.scheduled_end - now).total_seconds()
                text += f"；剩餘：{format_duration(left)}"
            self.elapsed_var.set(text)
            self._update_estimate("預估匯出大小", elapsed)
            if int(elapsed) % 30 == 0:
                self.power_blocker.pulse()
            # 時長由 FFmpeg 的 -t 精準控制，這裡多留幾秒，只作為保險。
            end_dt = self.active_config["end_dt"] if self.active_config else None
            grace = timedelta(0) if self.scheduled_end == end_dt else timedelta(seconds=10)
            if self.scheduled_end and now >= self.scheduled_end + grace and not self.stop_requested:
                self._log("已達結束時間，自動停止錄製。")
                self._stop_recording()

        elif not self.waiting_schedule and not self.active_config:
            self.elapsed_var.set("錄製時間：00:00:00")
            try:
                planned = parse_time_parts(*(var.get() for var in self.duration_vars))
            except ValueError:
                planned = 0
            if planned:
                self._update_estimate(f"錄滿 {format_duration(planned)} 預估大小", planned)
            else:
                self._update_estimate("每小時預估大小", 3600)
            if self.auto_name_var.get():
                self.filename_var.set(default_base_name())

        self.root.after(1000, self._ui_tick)

    def _log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_queue.put(f"[{timestamp}] {message}")

    def _log_tick(self) -> None:
        try:
            while True:
                message = self.log_queue.get_nowait()
                self.log_text.insert("end", message + "\n")
                self.log_text.see("end")
        except queue.Empty:
            pass
        self.root.after(250, self._log_tick)

    def _on_close(self) -> None:
        if self.recording:
            if not messagebox.askyesno("錄製中", "目前正在錄製，確定要停止並關閉嗎？"):
                return
            self._stop_recording()
            self.root.after(1000, self.root.destroy)
            return
        self.power_blocker.disable()
        self.root.destroy()


def main() -> None:
    if os.name != "nt":
        print("此工具設計給 Windows 使用。")
    root = tk.Tk()
    app = RecorderApp(root)
    root.protocol("WM_DELETE_WINDOW", app._on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
