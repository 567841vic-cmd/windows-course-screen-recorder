# -*- coding: utf-8 -*-
"""
以 WASAPI loopback 擷取 Windows 正在播放的聲音，並透過本機 TCP 連線送給 FFmpeg。

只使用標準函式庫，不需要立體聲混音、虛擬音訊線或額外套件。

重點：
- 沒有聲音播放時，WASAPI 不會送出任何資料，因此依時間戳記補上靜音，
  否則錄出來的聲音會比畫面短、逐漸不同步。
- 錄製途中切換預設播放裝置（例如接上藍牙耳機）時，會自動改擷取新裝置。
"""

from __future__ import annotations

import array
import ctypes
import queue
import socket
import threading
import time
import uuid
from typing import Callable

RATE = 48000
CHANNELS = 2
FRAME_BYTES = CHANNELS * 4  # 32-bit float

# 時間戳記與已輸出長度相差超過此值才修正，避免一般抖動造成雜音。
SYNC_TOLERANCE_FRAMES = RATE * 40 // 1000
# 超過這段時間沒有資料，就視為沒有聲音播放。
SILENCE_LAG_SECONDS = 0.25


class LoopbackError(RuntimeError):
    pass


class Timeline:
    """把帶時間戳記的音訊片段排成連續資料：缺口補靜音，重疊則裁掉。"""

    def __init__(self, start: float) -> None:
        self.start = start
        self.frames = 0

    def _frame_at(self, when: float) -> int:
        return round((when - self.start) * RATE)

    def fill_until(self, when: float) -> bytes:
        missing = self._frame_at(when) - self.frames
        if missing <= 0:
            return b""
        self.frames += missing
        return bytes(missing * FRAME_BYTES)

    def add(self, when: float, data: bytes) -> bytes:
        gap = self._frame_at(when) - self.frames
        prefix = b""
        if gap > SYNC_TOLERANCE_FRAMES:
            prefix = self.fill_until(when)
        elif gap < -SYNC_TOLERANCE_FRAMES:
            data = data[-gap * FRAME_BYTES :]
        self.frames += len(data) // FRAME_BYTES
        return prefix + data


class _GUID(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]

    def __init__(self, text: str) -> None:
        super().__init__()
        self.raw[:] = uuid.UUID(text).bytes_le


class _WaveFormat(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


_CLSID_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
_IID_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
_IID_AUDIO_CLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
_IID_CAPTURE_CLIENT = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"

_CLSCTX_ALL = 23
_STREAM_FLAGS = 0x00020000 | 0x80000000 | 0x08000000  # LOOPBACK, AUTOCONVERTPCM, SRC_DEFAULT_QUALITY
_BUFFER_SILENT = 0x2
_BUFFER_TIMESTAMP_ERROR = 0x4


def _call(obj: ctypes.c_void_p, index: int, *args) -> int:
    """呼叫 COM 物件 vtable 中的第 index 個方法。"""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *(type(a) for a in args))
    result = prototype(vtable[index])(obj, *args)
    if result < 0:
        raise LoopbackError(f"WASAPI 錯誤碼 0x{result & 0xFFFFFFFF:08X}")
    return result


def _release(obj: ctypes.c_void_p | None) -> None:
    if obj:
        _call(obj, 2)


def _ref(value) -> ctypes.c_void_p:
    return ctypes.cast(ctypes.byref(value), ctypes.c_void_p)


class _Clock:
    """QueryPerformanceCounter，單位為秒；與 WASAPI 時間戳記使用同一時鐘。"""

    def __init__(self) -> None:
        self._query = ctypes.windll.kernel32.QueryPerformanceCounter
        frequency = ctypes.c_int64()
        ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(frequency))
        self._frequency = frequency.value

    def now(self) -> float:
        counter = ctypes.c_int64()
        self._query(ctypes.byref(counter))
        return counter.value / self._frequency


class _PropertyKey(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_uint32)]


class _PropVariant(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_uint16),
        ("reserved", ctypes.c_uint16 * 3),
        ("pointer", ctypes.c_void_p),
        ("padding", ctypes.c_void_p),
    ]


def _create_enumerator(enumerator: ctypes.c_void_p) -> None:
    clsid, iid = _GUID(_CLSID_ENUMERATOR), _GUID(_IID_ENUMERATOR)
    result = ctypes.windll.ole32.CoCreateInstance(
        ctypes.byref(clsid), None, _CLSCTX_ALL, ctypes.byref(iid), ctypes.byref(enumerator)
    )
    if result < 0:
        raise LoopbackError(f"無法使用 Windows 音訊服務（0x{result & 0xFFFFFFFF:08X}）。")


def _read_id(device: ctypes.c_void_p) -> str:
    pointer = ctypes.c_void_p()
    _call(device, 5, _ref(pointer))
    try:
        return ctypes.wstring_at(pointer.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(pointer)


def _read_name(device: ctypes.c_void_p) -> str:
    store, value = ctypes.c_void_p(), _PropVariant()
    key = _PropertyKey(_GUID("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)  # FriendlyName
    _call(device, 4, ctypes.c_uint32(0), _ref(store))
    try:
        _call(store, 5, _ref(key), _ref(value))
        is_text = value.vt == 31 and value.pointer
        return ctypes.wstring_at(value.pointer) if is_text else ""
    finally:
        ctypes.windll.ole32.PropVariantClear(ctypes.byref(value))
        _release(store)


def list_output_devices() -> list[tuple[str, str]]:
    """列出使用中的播放裝置，回傳 [(名稱, 裝置 ID), ...]。"""
    initialized = ctypes.windll.ole32.CoInitializeEx(None, 2) >= 0
    enumerator, collection = ctypes.c_void_p(), ctypes.c_void_p()
    devices: list[tuple[str, str]] = []
    try:
        _create_enumerator(enumerator)
        _call(enumerator, 3, ctypes.c_int(0), ctypes.c_uint32(1), _ref(collection))
        count = ctypes.c_uint32()
        _call(collection, 3, _ref(count))
        for index in range(count.value):
            device = ctypes.c_void_p()
            _call(collection, 4, ctypes.c_uint32(index), _ref(device))
            try:
                devices.append((_read_name(device), _read_id(device)))
            finally:
                _release(device)
    finally:
        _release(collection)
        _release(enumerator)
        if initialized:
            ctypes.windll.ole32.CoUninitialize()
    return devices


class _Output:
    """播放裝置的 loopback 擷取串流；wanted_id 為空字串時使用預設播放裝置。"""

    def __init__(self, wanted_id: str = "") -> None:
        self.wanted_id = wanted_id
        self.enumerator = ctypes.c_void_p()
        self.client = ctypes.c_void_p()
        self.capture = ctypes.c_void_p()
        self.device_id = ""
        try:
            self._open()
        except Exception:
            self.close()
            raise

    def _open(self) -> None:
        _create_enumerator(self.enumerator)
        device = self._find_device()
        try:
            self.device_id = _read_id(device)
            iid = _GUID(_IID_AUDIO_CLIENT)
            _call(
                device, 3, _ref(iid), ctypes.c_uint32(_CLSCTX_ALL), ctypes.c_void_p(), _ref(self.client)
            )
        finally:
            _release(device)

        wave = _WaveFormat(3, CHANNELS, RATE, RATE * FRAME_BYTES, FRAME_BYTES, 32, 0)
        _call(
            self.client,
            3,
            ctypes.c_int(0),  # 共用模式
            ctypes.c_uint32(_STREAM_FLAGS),
            ctypes.c_int64(10_000_000),  # 1 秒緩衝
            ctypes.c_int64(0),
            _ref(wave),
            ctypes.c_void_p(),
        )
        iid = _GUID(_IID_CAPTURE_CLIENT)
        _call(self.client, 14, _ref(iid), _ref(self.capture))
        _call(self.client, 10)

    def _find_device(self) -> ctypes.c_void_p:
        device = ctypes.c_void_p()
        try:
            if self.wanted_id:
                _call(self.enumerator, 5, ctypes.c_wchar_p(self.wanted_id), _ref(device))
            else:
                _call(self.enumerator, 4, ctypes.c_int(0), ctypes.c_int(0), _ref(device))
        except LoopbackError as exc:
            raise LoopbackError(f"找不到可用的播放裝置（喇叭或耳機）。{exc}") from exc
        return device

    def is_current(self) -> bool:
        device = self._find_device()
        try:
            return _read_id(device) == self.device_id
        finally:
            _release(device)

    def read(self) -> tuple[float | None, bytes] | None:
        """回傳 (時間戳記, 資料)；目前沒有資料時回傳 None。"""
        size = ctypes.c_uint32()
        _call(self.capture, 5, _ref(size))
        if not size.value:
            return None
        data, frames, flags = ctypes.c_void_p(), ctypes.c_uint32(), ctypes.c_uint32()
        position, qpc = ctypes.c_uint64(), ctypes.c_uint64()
        _call(self.capture, 3, _ref(data), _ref(frames), _ref(flags), _ref(position), _ref(qpc))
        length = frames.value * FRAME_BYTES
        if flags.value & _BUFFER_SILENT or not data.value:
            chunk = bytes(length)
        else:
            chunk = ctypes.string_at(data.value, length)
        _call(self.capture, 4, frames)
        when = None if flags.value & _BUFFER_TIMESTAMP_ERROR else qpc.value / 10_000_000
        return when, chunk

    def close(self) -> None:
        for name in ("capture", "client", "enumerator"):
            obj = getattr(self, name)
            setattr(self, name, ctypes.c_void_p())
            try:
                if name == "client" and obj:
                    _call(obj, 11)
            except LoopbackError:
                pass
            _release(obj)


class SystemAudioStream:
    """擷取系統聲音，並以原始 PCM 供 FFmpeg 讀取。

    使用順序：start() → 以 input_args() 啟動 FFmpeg → set_video_start() → stop()
    """

    def __init__(
        self, log: Callable[[str], None] = lambda _message: None, device_id: str = ""
    ) -> None:
        self._log = log
        self._device_id = device_id
        self._clock = _Clock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._video_known = threading.Event()
        self._error: Exception | None = None
        self._video_start: float | None = None
        self._chunks: queue.Queue[bytes | None] = queue.Queue()
        self._server: socket.socket | None = None
        self._origin = 0.0
        self.heard_sound = False

    def start(self) -> None:
        """開始擷取；若裝置無法開啟會直接拋出例外。"""
        self._server = socket.create_server(("127.0.0.1", 0), backlog=1)
        self._server.settimeout(0.5)
        self._origin = self._clock.now()
        threading.Thread(target=self._capture_loop, daemon=True).start()
        self._ready.wait(10)
        if self._error or not self._ready.is_set():
            self.stop()
            raise LoopbackError(str(self._error or "開啟播放裝置逾時。"))
        threading.Thread(target=self._send_loop, daemon=True).start()

    def input_args(self) -> list[str]:
        assert self._server is not None
        port = self._server.getsockname()[1]
        return [
            "-probesize", "32", "-analyzeduration", "0",
            "-f", "f32le", "-ar", str(RATE), "-ac", str(CHANNELS),
            "-i", f"tcp://127.0.0.1:{port}",
        ]  # fmt: skip

    def set_video_start(self, epoch_seconds: float) -> None:
        """告知第一格畫面的時間（Unix 時間），讓聲音從同一刻開始。"""
        if not self._video_known.is_set():
            self._video_start = self._clock.now() - (time.time() - epoch_seconds)
            self._video_known.set()

    def stop(self) -> None:
        self._stop.set()
        self._video_known.set()
        if self._server is not None:
            self._server.close()

    def _capture_loop(self) -> None:
        ole32 = ctypes.windll.ole32
        initialized = ole32.CoInitializeEx(None, 0) >= 0
        output: _Output | None = None
        try:
            output = _Output(self._device_id)
            self._ready.set()
            timeline = Timeline(self._origin)
            next_check = self._clock.now() + 2
            while not self._stop.is_set():
                now = self._clock.now()
                try:
                    if output is None or (now >= next_check and not output.is_current()):
                        if output is not None:
                            output.close()
                            output = None
                        output = _Output(self._device_id)
                        self._log("播放裝置已變更，已重新連接擷取來源。")
                    if now >= next_check:
                        next_check = now + 2
                    while (packet := output.read()) is not None:
                        when, data = packet
                        self._note_sound(data)
                        if when is None:
                            when = timeline.start + timeline.frames / RATE
                        self._chunks.put(timeline.add(when, data))
                except LoopbackError:
                    # 裝置被拔除或切換中：先補靜音，稍後重試。
                    if output is not None:
                        output.close()
                        output = None
                    self._stop.wait(0.5)
                silence = timeline.fill_until(self._clock.now() - SILENCE_LAG_SECONDS)
                if silence:
                    self._chunks.put(silence)
                self._stop.wait(0.01)
        except Exception as exc:
            self._error = exc
            if self._ready.is_set():
                self._log(f"系統聲音擷取中斷：{exc}")
        finally:
            self._ready.set()
            self._chunks.put(None)
            if output is not None:
                output.close()
            if initialized:
                ole32.CoUninitialize()

    def _note_sound(self, data: bytes) -> None:
        if not self.heard_sound and data.strip(b"\0"):
            samples = array.array("f", data)
            self.heard_sound = max(max(samples), -min(samples)) > 1e-4

    def _send_loop(self) -> None:
        connection: socket.socket | None = None
        try:
            while connection is None:
                try:
                    connection, _address = self._server.accept()
                except TimeoutError:
                    if self._stop.is_set():
                        return
            connection.settimeout(None)
            connected_at = self._clock.now()
            self._video_known.wait(3)
            start = self._video_start if self._video_start is not None else connected_at
            skip = max(0, round((start - self._origin) * RATE)) * FRAME_BYTES
            while (chunk := self._chunks.get()) is not None:
                if skip:
                    dropped = min(skip, len(chunk))
                    skip -= dropped
                    chunk = chunk[dropped:]
                if chunk:
                    connection.sendall(chunk)
        except OSError:
            pass  # FFmpeg 已結束或已停止擷取
        finally:
            self._stop.set()
            if connection is not None:
                connection.close()
