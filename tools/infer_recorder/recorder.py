#!/usr/bin/python3
"""Monitor and record the local PulseAudio output and microphone on infer-1."""
from collections import deque
from datetime import datetime
import math
import os
from pathlib import Path
import subprocess
import tempfile
import wave

import gi
import numpy as np

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

RATE = 48000
BIN = RATE // 100  # 10 ms for each point in the scrolling waveform.
HISTORY = 350
MAX_SAMPLES = (2**32 - 128) // 2  # RIFF size limit for a mono 16-bit WAV.


def default_device(kind):
    return subprocess.check_output(["pactl", "get-default-" + kind], text=True, timeout=3).strip()


def capture_command():
    microphone = default_device("source")
    if microphone.endswith(".monitor"):
        raise ValueError("默认输入为播放回环，请在系统声音设置中选择麦克风。")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    for source, channels in [(default_device("sink") + ".monitor", 2), (microphone, 1)]:
        cmd += ["-thread_queue_size", "128", "-f", "pulse", "-sample_rate", str(RATE),
                "-channels", str(channels), "-fragment_size", str(BIN * 2 * channels), "-i", source]
    # Transport the two sources as separate channels until display and recording.
    filters = ("[0:a]aresample=async=1000,pan=mono|c0=0.5*c0+0.5*c1[system];"
               "[1:a]aresample=async=1000[mic];"
               "[system][mic]join=inputs=2:channel_layout=stereo:map=0.0-FL|1.0-FR[out]")
    return cmd + ["-filter_complex", filters, "-map", "[out]", "-f", "s16le", "pipe:1"]


class Waveform(Gtk.Box):
    def __init__(self, name, color):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.color = color
        self.points = deque(maxlen=HISTORY)
        self.title = Gtk.Label(label=name, xalign=0)
        self.level = Gtk.Label(label="— dBFS", xalign=1)
        row = Gtk.Box()
        row.pack_start(self.title, True, True, 0)
        row.pack_end(self.level, False, False, 0)
        self.pack_start(row, False, False, 0)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_size_request(380, 66)
        self.canvas.connect("draw", self.draw)
        self.pack_start(self.canvas, True, True, 0)
        self.peak = 0

    def update(self):
        peak = self.peak
        self.peak = 0
        self.level.set_text(f"{20 * math.log10(peak / 32768):.1f} dBFS" if peak else "−∞ dBFS")
        self.canvas.queue_draw()

    def draw(self, area, ctx):
        width, height = area.get_allocated_width(), area.get_allocated_height()
        ctx.set_source_rgb(0.08, 0.10, 0.13)
        ctx.paint()
        ctx.set_source_rgb(0.25, 0.29, 0.32)
        ctx.move_to(0, height / 2)
        ctx.line_to(width, height / 2)
        ctx.stroke()
        ctx.set_source_rgb(*self.color)
        step = width / HISTORY
        x = (HISTORY - len(self.points)) * step
        ctx.set_line_width(max(1, step))
        for low, high in self.points:
            # Square-root display scale keeps quiet speech visible.
            for fn, value in ((ctx.move_to, low), (ctx.line_to, high)):
                y = math.copysign(math.sqrt(abs(int(value)) / 32768), value)
                fn(x, height * (0.5 - 0.48 * y))
            x += step
        ctx.stroke()
        return False


class Recorder(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="local.pjlab.InferRecorder")
        self.window = self.capture = self.audio = None
        self.file = None
        self.pending = b""
        self.watch = self.retry = self.refresh = 0
        self.desktop = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP)
                            or Path.home() / "Desktop")

    def do_activate(self):
        if self.window:
            self.window.present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title="infer-1 录音")
        self.window.set_default_size(550, 330)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=18)
        self.tracks = [Waveform("服务器播放", (0.32, 0.81, 0.77)),
                       Waveform("麦克风输入", (0.98, 0.71, 0.40))]
        for track in self.tracks:
            box.pack_start(track, True, True, 0)
        self.status = Gtk.Label(xalign=0)
        self.status.set_line_wrap(True)
        box.pack_start(self.status, False, False, 0)
        buttons = Gtk.Box(spacing=8)
        self.start = Gtk.Button(label="开始录音")
        self.stop = Gtk.Button(label="结束录音")
        self.start.get_style_context().add_class("suggested-action")
        self.start.connect("clicked", self.begin)
        self.stop.connect("clicked", lambda _: self.finish())
        self.start.set_sensitive(False)
        self.stop.set_sensitive(False)
        for button in (self.start, self.stop):
            buttons.pack_start(button, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self.window.add(box)
        self.window.show_all()
        self.refresh = GLib.timeout_add(100, self.redraw)
        self.connect_audio()

    def connect_audio(self):
        self.retry = 0
        self.pending = b""
        for track in self.tracks:
            track.points.clear()
        try:
            command = capture_command()
            with tempfile.TemporaryFile() as errors:
                self.capture = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors)
                self.errors = os.fdopen(os.dup(errors.fileno()), "rb")
            self.watch = GLib.io_add_watch(self.capture.stdout.fileno(), GLib.PRIORITY_DEFAULT,
                                           GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self.receive)
            self.status.set_text("正在连接音频设备…")
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            self.schedule_retry(str(exc))
        return False

    def schedule_retry(self, error):
        self.status.set_text(f"{error}　稍后重连。")
        self.start.set_sensitive(False)
        self.retry = GLib.timeout_add_seconds(4, self.connect_audio)

    def receive(self, fd, condition):
        block = os.read(fd, 65536)
        if not block:
            self.watch = 0
            saved = self.finish() if self.audio else None
            self.close_capture()
            self.errors.seek(0)
            detail = self.errors.read(240).decode(errors="replace").strip()
            self.errors.close()
            message = f"采集中断，已保存 {saved.name}" if saved else (detail or "采集中断")
            self.schedule_retry(message)
            return False
        self.pending += block
        size = len(self.pending) // (BIN * 4) * (BIN * 4)
        if not size:
            return True
        frames = np.frombuffer(self.pending[:size], dtype="<i2").reshape(-1, BIN, 2)
        self.pending = self.pending[size:]
        lows, highs = frames.min(axis=1), frames.max(axis=1)
        for ch, track in enumerate(self.tracks):
            track.points.extend(zip(lows[:, ch], highs[:, ch]))
            track.peak = max(track.peak, -int(lows[:, ch].min()), int(highs[:, ch].max()))
        if not self.audio and not self.start.get_sensitive():
            self.start.set_sensitive(True)
            self.status.set_text("正在监听 · 录音保存到桌面")
        if self.audio:
            try:
                if self.audio.getnframes() + size // 4 > MAX_SAMPLES:
                    self.finish()
                    self.begin()
                if self.audio:
                    mixed = (frames.sum(axis=2, dtype=np.int32) // 2).astype("<i2")
                    self.audio.writeframes(mixed.tobytes())
            except (OSError, wave.Error) as exc:
                self.finish()
                self.status.set_text(f"录音写入失败：{exc}")
        return True

    def begin(self, *_):
        if self.audio or not self.start.get_sensitive():
            return
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        base = f"infer-1_{stamp}"
        try:
            self.desktop.mkdir(parents=True, exist_ok=True)
            for index in range(10000):
                suffix = f"_{index}" if index else ""
                path = self.desktop / f"{base}{suffix}.wav"
                try:
                    self.file = path.open("xb")
                    break
                except FileExistsError:
                    continue
            else:
                raise FileExistsError("同名录音过多")
            self.path = path
            self.audio = wave.open(self.file, "wb")
            self.audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            self.audio.writeframes(b"")
            self.start.set_sensitive(False)
            self.stop.set_sensitive(True)
            self.redraw()
        except (OSError, wave.Error) as exc:
            self.finish()
            self.status.set_text(f"无法创建录音：{exc}")

    def finish(self):
        if self.audio is None:
            if self.file:
                self.file.close()
                self.file = None
            return None
        try:
            self.audio.close()
            self.file.close()
            self.status.set_text(f"已保存到桌面 · {self.path.name}")
            return self.path
        except (OSError, wave.Error) as exc:
            self.status.set_text(f"保存录音失败：{exc}")
            return None
        finally:
            self.audio = self.file = None
            self.stop.set_sensitive(False)
            self.start.set_sensitive(self.capture is not None)

    def redraw(self):
        for track in self.tracks:
            track.update()
        if self.audio:
            seconds = self.audio.getnframes() // RATE
            self.status.set_text(f"录音中　{seconds // 60:02d}:{seconds % 60:02d}　·　{self.path.name}")
        return True

    def close_capture(self):
        if self.capture:
            self.capture.stdout.close()
            self.capture.terminate()
            try:
                self.capture.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.capture.kill()
                self.capture.wait()
            self.capture = None

    def do_shutdown(self):
        for source in (self.watch, self.retry, self.refresh):
            if source:
                GLib.source_remove(source)
        if self.audio:
            self.finish()
        if self.capture:
            self.close_capture()
            self.errors.close()
        Gtk.Application.do_shutdown(self)


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(Recorder().run())
