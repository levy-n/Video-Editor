# ============================================================
# Video Editor - Trim, Merge, Compress, Convert
#
# Standalone Python GUI application using customtkinter + FFmpeg
# Python 3.10+ | customtkinter | FFmpeg in PATH
# ============================================================

import os
import sys
import re
import json
import shutil
import tempfile
import subprocess
import threading
from pathlib import Path
from typing import Optional, Callable
from tkinter import filedialog, messagebox

import customtkinter as ctk

# --- Constants ---
APP_NAME = "Video Editor"
APP_VERSION = "1.0.0"
WINDOW_SIZE = "1000x750"
MIN_WIDTH = 900
MIN_HEIGHT = 650
SUPPORTED_FORMATS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".wmv", ".ts"}
VIDEO_FILETYPES = [("Video Files", " ".join(f"*{ext}" for ext in SUPPORTED_FORMATS))]
PROGRESS_RE = re.compile(r"time=(\d{2}):(\d{2}):(\d{2})\.(\d{2})")

# --- Appearance ---
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# Windows: hide console window for subprocesses
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# ============================================================
# Section 2: FFProbe — probe video metadata
# ============================================================

class FFProbe:
    """Static utility to probe video files with ffprobe."""

    @staticmethod
    def get_duration(filepath: str) -> float:
        """Return video duration in seconds."""
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "csv=p=0",
            filepath,
        ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                creationflags=_SUBPROCESS_FLAGS,
            )
            return float(result.stdout.strip())
        except (ValueError, FileNotFoundError):
            return 0.0

    @staticmethod
    def get_info(filepath: str) -> dict:
        """Return dict with duration, size_mb, video_codec, audio_codec, resolution."""
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries",
            "format=duration,size:stream=codec_name,codec_type,width,height",
            "-of", "json",
            filepath,
        ]
        info = {
            "duration": 0.0, "size_mb": 0.0,
            "video_codec": "unknown", "audio_codec": "unknown",
            "width": 0, "height": 0,
        }
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                creationflags=_SUBPROCESS_FLAGS,
            )
            data = json.loads(result.stdout)

            fmt = data.get("format", {})
            info["duration"] = float(fmt.get("duration", 0))
            info["size_mb"] = int(fmt.get("size", 0)) / (1024 * 1024)

            for stream in data.get("streams", []):
                if stream.get("codec_type") == "video":
                    info["video_codec"] = stream.get("codec_name", "unknown")
                    info["width"] = stream.get("width", 0)
                    info["height"] = stream.get("height", 0)
                elif stream.get("codec_type") == "audio":
                    info["audio_codec"] = stream.get("codec_name", "unknown")
        except (json.JSONDecodeError, FileNotFoundError, ValueError):
            pass
        return info


# ============================================================
# Section 3: FFmpegRunner — execute with real-time progress
# ============================================================

class FFmpegRunner:
    """Run FFmpeg commands with real-time progress tracking."""

    def __init__(
        self,
        on_progress: Optional[Callable[[float], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ):
        self.on_progress = on_progress
        self.on_log = on_log
        self.process: Optional[subprocess.Popen] = None
        self.total_duration = 0.0
        self.cancelled = False

    def run(self, cmd: list[str], total_duration: float = 0.0) -> tuple[bool, str]:
        """Execute command, parse stderr for progress. Returns (success, output)."""
        self.total_duration = total_duration
        self.cancelled = False

        self.process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_SUBPROCESS_FLAGS,
        )

        output_lines = []
        buffer = ""
        while True:
            chunk = self.process.stderr.read(1)
            if not chunk:
                break
            char = chunk.decode("utf-8", errors="replace")
            if char in ("\r", "\n"):
                if buffer.strip():
                    line = buffer.strip()
                    output_lines.append(line)
                    if self.on_log:
                        self.on_log(line)
                    self._parse_progress(line)
                buffer = ""
            else:
                buffer += char

        if buffer.strip():
            output_lines.append(buffer.strip())
            if self.on_log:
                self.on_log(buffer.strip())

        self.process.wait()
        return (self.process.returncode == 0, "\n".join(output_lines))

    def _parse_progress(self, line: str):
        """Parse FFmpeg stderr for time= field and report progress."""
        match = PROGRESS_RE.search(line)
        if match and self.total_duration > 0 and self.on_progress:
            h, m, s, cs = match.groups()
            current = int(h) * 3600 + int(m) * 60 + int(s) + int(cs) / 100
            percent = min((current / self.total_duration) * 100, 100.0)
            self.on_progress(percent)

    def cancel(self):
        """Kill the running FFmpeg process."""
        self.cancelled = True
        if self.process:
            self.process.terminate()


# ============================================================
# Section 4: Reusable Widgets
# ============================================================

class FileDropZone(ctk.CTkFrame):
    """Click-to-browse file picker with optional drag-and-drop."""

    def __init__(
        self,
        master,
        on_files_selected: Callable[[list[str]], None],
        multiple: bool = False,
        label_text: str = "Click to browse for video files",
    ):
        super().__init__(
            master, height=90, corner_radius=10,
            border_width=2, border_color="gray40",
        )
        self.on_files_selected = on_files_selected
        self.multiple = multiple

        self.label = ctk.CTkLabel(
            self, text=label_text,
            font=ctk.CTkFont(size=14),
            text_color="gray60",
        )
        self.label.pack(expand=True, fill="both", padx=20, pady=20)

        self.label.bind("<Button-1>", self._browse)
        self.bind("<Button-1>", self._browse)

        # Hover effect
        self.bind("<Enter>", lambda e: self.configure(border_color="dodgerblue"))
        self.bind("<Leave>", lambda e: self.configure(border_color="gray40"))
        self.label.bind("<Enter>", lambda e: self.configure(border_color="dodgerblue"))
        self.label.bind("<Leave>", lambda e: self.configure(border_color="gray40"))

        self._setup_dnd()

    def _browse(self, event=None):
        if self.multiple:
            paths = filedialog.askopenfilenames(filetypes=VIDEO_FILETYPES)
            paths = list(paths) if paths else []
        else:
            path = filedialog.askopenfilename(filetypes=VIDEO_FILETYPES)
            paths = [path] if path else []
        valid = [p for p in paths if Path(p).suffix.lower() in SUPPORTED_FORMATS]
        if valid:
            self.on_files_selected(valid)

    def _setup_dnd(self):
        """Try to register tkinterdnd2 drag-and-drop, fall back gracefully."""
        try:
            self.drop_target_register("DND_Files")
            self.dnd_bind("<<Drop>>", self._on_drop)
        except Exception:
            pass

    def _on_drop(self, event):
        raw = event.data
        # tkinterdnd2 wraps paths with spaces in braces
        if "{" in raw:
            paths = re.findall(r"\{([^}]+)\}", raw)
        else:
            paths = raw.split()
        valid = [p for p in paths if Path(p).suffix.lower() in SUPPORTED_FORMATS]
        if valid:
            self.on_files_selected(valid if self.multiple else valid[:1])


class TimeInput(ctk.CTkFrame):
    """HH:MM:SS time input with 3 entry fields."""

    def __init__(self, master, label: str = "Time"):
        super().__init__(master, fg_color="transparent")

        ctk.CTkLabel(self, text=label, font=ctk.CTkFont(size=13)).pack(side="left", padx=(0, 8))

        self.h_var = ctk.StringVar(value="00")
        self.m_var = ctk.StringVar(value="00")
        self.s_var = ctk.StringVar(value="00")

        for i, (var, placeholder) in enumerate([
            (self.h_var, "HH"), (self.m_var, "MM"), (self.s_var, "SS")
        ]):
            entry = ctk.CTkEntry(
                self, width=50, textvariable=var,
                justify="center", font=ctk.CTkFont(size=14, family="Consolas"),
            )
            entry.pack(side="left")
            if i < 2:
                ctk.CTkLabel(self, text=":", font=ctk.CTkFont(size=14, weight="bold")).pack(side="left", padx=2)

    def get_time_str(self) -> str:
        """Return time as HH:MM:SS string."""
        h = self.h_var.get().zfill(2)
        m = self.m_var.get().zfill(2)
        s = self.s_var.get().zfill(2)
        return f"{h}:{m}:{s}"

    def get_seconds(self) -> Optional[float]:
        """Return time in seconds, or None if invalid."""
        try:
            h = int(self.h_var.get())
            m = int(self.m_var.get())
            s = int(self.s_var.get())
            if h < 0 or m < 0 or m > 59 or s < 0 or s > 59:
                return None
            return h * 3600 + m * 60 + s
        except ValueError:
            return None

    def set_seconds(self, total_seconds: float):
        """Set time from seconds."""
        total = int(total_seconds)
        h = total // 3600
        m = (total % 3600) // 60
        s = total % 60
        self.h_var.set(str(h).zfill(2))
        self.m_var.set(str(m).zfill(2))
        self.s_var.set(str(s).zfill(2))


class ConsoleLog(ctk.CTkFrame):
    """Collapsible console log with monospaced font."""

    def __init__(self, master):
        super().__init__(master, fg_color="transparent")
        self.expanded = False

        self.toggle_btn = ctk.CTkButton(
            self, text="Console Log  [+]", height=28,
            command=self.toggle, anchor="w",
            fg_color="gray25", hover_color="gray35",
            font=ctk.CTkFont(size=12),
        )
        self.toggle_btn.pack(fill="x")

        self.textbox = ctk.CTkTextbox(
            self, height=160,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color="gray12",
        )

    def toggle(self):
        self.expanded = not self.expanded
        if self.expanded:
            self.textbox.pack(fill="both", expand=True, pady=(5, 0))
            self.toggle_btn.configure(text="Console Log  [-]")
        else:
            self.textbox.pack_forget()
            self.toggle_btn.configure(text="Console Log  [+]")

    def log(self, text: str):
        self.textbox.configure(state="normal")
        self.textbox.insert("end", text + "\n")
        self.textbox.see("end")
        self.textbox.configure(state="disabled")

    def log_command(self, cmd: list[str]):
        """Log the exact FFmpeg command."""
        safe_cmd = " ".join(f'"{c}"' if " " in c else c for c in cmd)
        self.log(f"\n$ {safe_cmd}\n")

    def clear(self):
        self.textbox.configure(state="normal")
        self.textbox.delete("1.0", "end")
        self.textbox.configure(state="disabled")


# ============================================================
# Section 5: Tab Classes
# ============================================================

def _format_duration(seconds: float) -> str:
    """Format seconds as HH:MM:SS."""
    h = int(seconds) // 3600
    m = (int(seconds) % 3600) // 60
    s = int(seconds) % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def _default_output(input_path: str, suffix: str, ext: Optional[str] = None) -> str:
    """Generate default output path: input_suffix.ext in same directory."""
    p = Path(input_path)
    out_ext = ext if ext else p.suffix
    return str(p.with_name(f"{p.stem}_{suffix}{out_ext}"))


class TrimTab(ctk.CTkFrame):
    """Video trimming tool with start/end time inputs."""

    def __init__(self, master, app: "VideoEditorApp"):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.input_file = ""
        self.duration = 0.0
        self._build_ui()

    def _build_ui(self):
        # File picker
        self.drop_zone = FileDropZone(self, on_files_selected=self._on_file)
        self.drop_zone.pack(fill="x", padx=10, pady=(10, 5))

        # File info
        self.file_info = ctk.CTkLabel(
            self, text="No file selected",
            font=ctk.CTkFont(size=12), text_color="gray60",
        )
        self.file_info.pack(fill="x", padx=15, pady=(0, 10))

        # Time inputs row
        time_frame = ctk.CTkFrame(self, fg_color="transparent")
        time_frame.pack(fill="x", padx=10, pady=5)

        self.start_time = TimeInput(time_frame, label="Start")
        self.start_time.pack(side="left", padx=(0, 30))

        self.end_time = TimeInput(time_frame, label="End")
        self.end_time.pack(side="left")

        # Copy toggle
        toggle_frame = ctk.CTkFrame(self, fg_color="transparent")
        toggle_frame.pack(fill="x", padx=10, pady=10)

        self.copy_switch = ctk.CTkSwitch(
            toggle_frame, text="Stream Copy (fast, cuts at keyframes)",
            font=ctk.CTkFont(size=13),
        )
        self.copy_switch.select()  # ON by default
        self.copy_switch.pack(side="left")

        # Action button
        self.trim_btn = ctk.CTkButton(
            self, text="Trim Video", height=40,
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._start_trim,
        )
        self.trim_btn.pack(pady=15)

    def _on_file(self, paths: list[str]):
        self.input_file = paths[0]
        info = FFProbe.get_info(self.input_file)
        self.duration = info["duration"]
        self.end_time.set_seconds(self.duration)
        self.file_info.configure(
            text=(
                f"{Path(self.input_file).name}  |  "
                f"{_format_duration(info['duration'])}  |  "
                f"{info['size_mb']:.1f} MB  |  "
                f"{info['video_codec']} / {info['audio_codec']}  |  "
                f"{info['width']}x{info['height']}"
            ),
            text_color="gray80",
        )

    def _validate(self) -> Optional[str]:
        if not self.input_file:
            return "No video file selected"
        if not os.path.exists(self.input_file):
            return "Selected file no longer exists"
        start = self.start_time.get_seconds()
        end = self.end_time.get_seconds()
        if start is None:
            return "Invalid start time"
        if end is None:
            return "Invalid end time"
        if start >= end:
            return "Start time must be before end time"
        if self.duration > 0 and end > self.duration + 1:
            return f"End time exceeds video duration ({_format_duration(self.duration)})"
        return None

    def _start_trim(self):
        error = self._validate()
        if error:
            messagebox.showwarning("Validation Error", error)
            return

        output = _default_output(self.input_file, "trimmed")
        start_str = self.start_time.get_time_str()
        end_str = self.end_time.get_time_str()

        if self.copy_switch.get():
            cmd = [
                "ffmpeg", "-y",
                "-ss", start_str, "-to", end_str,
                "-i", self.input_file,
                "-c", "copy",
                output,
            ]
        else:
            cmd = [
                "ffmpeg", "-y",
                "-ss", start_str, "-to", end_str,
                "-i", self.input_file,
                "-c:v", "libx264", "-preset", "medium", "-crf", "23",
                "-c:a", "aac", "-b:a", "128k",
                output,
            ]

        trim_dur = (self.end_time.get_seconds() or 0) - (self.start_time.get_seconds() or 0)
        self.app.run_ffmpeg_task(cmd, trim_dur, lambda ok, out: self._on_complete(ok, out, output))

    def _on_complete(self, success: bool, output_text: str, output_path: str):
        if success and os.path.exists(output_path):
            size_mb = os.path.getsize(output_path) / (1024 * 1024)
            self.app.set_status(f"Trim complete! Output: {size_mb:.1f} MB")
            if messagebox.askyesno("Success", f"Trim complete!\n{output_path}\n\nOpen containing folder?"):
                os.startfile(str(Path(output_path).parent))
        else:
            self.app.set_status("Trim failed")
            messagebox.showerror("Error", f"Trim failed.\n\n{_extract_error(output_text)}")


class MergeTab(ctk.CTkFrame):
    """Merge multiple videos using FFmpeg concat demuxer."""

    def __init__(self, master, app: "VideoEditorApp"):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.file_list: list[str] = []
        self._build_ui()

    def _build_ui(self):
        # Drop zone
        self.drop_zone = FileDropZone(
            self, on_files_selected=self._add_files,
            multiple=True, label_text="Click to add video files",
        )
        self.drop_zone.pack(fill="x", padx=10, pady=(10, 5))

        # File list
        list_container = ctk.CTkFrame(self, fg_color="transparent")
        list_container.pack(fill="both", expand=True, padx=10, pady=5)

        self.list_frame = ctk.CTkScrollableFrame(
            list_container, height=180, corner_radius=8,
            fg_color="gray14",
        )
        self.list_frame.pack(side="left", fill="both", expand=True)

        # Buttons column
        btn_col = ctk.CTkFrame(list_container, fg_color="transparent", width=100)
        btn_col.pack(side="right", fill="y", padx=(8, 0))

        for text, cmd in [
            ("Move Up", self._move_up),
            ("Move Down", self._move_down),
            ("Remove", self._remove_selected),
            ("Clear All", self._clear_all),
        ]:
            ctk.CTkButton(
                btn_col, text=text, width=90, height=32,
                font=ctk.CTkFont(size=12), command=cmd,
            ).pack(pady=3)

        # Selected index tracking
        self.selected_idx: Optional[int] = None
        self.item_widgets: list[ctk.CTkButton] = []

        # Action button
        self.merge_btn = ctk.CTkButton(
            self, text="Merge Videos", height=40,
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._start_merge,
        )
        self.merge_btn.pack(pady=15)

    def _add_files(self, paths: list[str]):
        for p in paths:
            if p not in self.file_list:
                self.file_list.append(p)
        self._refresh_list()

    def _refresh_list(self):
        for w in self.item_widgets:
            w.destroy()
        self.item_widgets.clear()

        for i, filepath in enumerate(self.file_list):
            name = Path(filepath).name
            btn = ctk.CTkButton(
                self.list_frame, text=f"  {i + 1}. {name}",
                anchor="w", height=30,
                font=ctk.CTkFont(size=12),
                fg_color="gray20" if i != self.selected_idx else "dodgerblue",
                hover_color="gray30",
                command=lambda idx=i: self._select(idx),
            )
            btn.pack(fill="x", pady=1)
            self.item_widgets.append(btn)

    def _select(self, idx: int):
        self.selected_idx = idx
        self._refresh_list()

    def _move_up(self):
        if self.selected_idx is not None and self.selected_idx > 0:
            i = self.selected_idx
            self.file_list[i - 1], self.file_list[i] = self.file_list[i], self.file_list[i - 1]
            self.selected_idx -= 1
            self._refresh_list()

    def _move_down(self):
        if self.selected_idx is not None and self.selected_idx < len(self.file_list) - 1:
            i = self.selected_idx
            self.file_list[i], self.file_list[i + 1] = self.file_list[i + 1], self.file_list[i]
            self.selected_idx += 1
            self._refresh_list()

    def _remove_selected(self):
        if self.selected_idx is not None and self.selected_idx < len(self.file_list):
            self.file_list.pop(self.selected_idx)
            self.selected_idx = None
            self._refresh_list()

    def _clear_all(self):
        self.file_list.clear()
        self.selected_idx = None
        self._refresh_list()

    def _start_merge(self):
        if len(self.file_list) < 2:
            messagebox.showwarning("Merge", "Add at least 2 video files to merge.")
            return

        for f in self.file_list:
            if not os.path.exists(f):
                messagebox.showwarning("Merge", f"File not found: {f}")
                return

        # Write concat list to temp file (use forward slashes)
        concat_content = "\n".join(
            f"file '{p.replace(os.sep, '/')}'" for p in self.file_list
        )
        temp_path = os.path.join(tempfile.gettempdir(), "ve_concat_list.txt")
        with open(temp_path, "w", encoding="utf-8") as f:
            f.write(concat_content)

        output = _default_output(self.file_list[0], "merged")
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", temp_path,
            "-c", "copy",
            output,
        ]

        # Total duration = sum of all files
        total_dur = sum(FFProbe.get_duration(f) for f in self.file_list)

        def on_complete(ok, out):
            try:
                os.remove(temp_path)
            except OSError:
                pass
            if ok and os.path.exists(output):
                size_mb = os.path.getsize(output) / (1024 * 1024)
                self.app.set_status(f"Merge complete! Output: {size_mb:.1f} MB")
                if messagebox.askyesno("Success", f"Merge complete!\n{output}\n\nOpen containing folder?"):
                    os.startfile(str(Path(output).parent))
            else:
                self.app.set_status("Merge failed")
                messagebox.showerror("Error", f"Merge failed.\n\n{_extract_error(out)}")

        self.app.run_ffmpeg_task(cmd, total_dur, on_complete)


class CompressTab(ctk.CTkFrame):
    """Smart compression using two-pass encoding to hit a target file size."""

    PRESETS = {
        "Discord (10 MB)": 10,
        "Email (20 MB)": 20,
        "Slack (25 MB)": 25,
        "WhatsApp (64 MB)": 64,
        "Custom": 0,
    }

    def __init__(self, master, app: "VideoEditorApp"):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.input_file = ""
        self.duration = 0.0
        self._build_ui()

    def _build_ui(self):
        self.drop_zone = FileDropZone(self, on_files_selected=self._on_file)
        self.drop_zone.pack(fill="x", padx=10, pady=(10, 5))

        self.file_info = ctk.CTkLabel(
            self, text="No file selected",
            font=ctk.CTkFont(size=12), text_color="gray60",
        )
        self.file_info.pack(fill="x", padx=15, pady=(0, 10))

        # Preset row
        preset_frame = ctk.CTkFrame(self, fg_color="transparent")
        preset_frame.pack(fill="x", padx=10, pady=5)

        ctk.CTkLabel(preset_frame, text="Target Size:", font=ctk.CTkFont(size=13)).pack(side="left", padx=(0, 8))
        self.preset_var = ctk.StringVar(value="Slack (25 MB)")
        self.preset_menu = ctk.CTkOptionMenu(
            preset_frame, values=list(self.PRESETS.keys()),
            variable=self.preset_var, command=self._on_preset_change,
            width=180,
        )
        self.preset_menu.pack(side="left")

        self.custom_entry = ctk.CTkEntry(
            preset_frame, width=80, placeholder_text="MB",
            font=ctk.CTkFont(size=13),
        )
        # Hidden by default (shown when Custom selected)

        # Audio bitrate
        audio_frame = ctk.CTkFrame(self, fg_color="transparent")
        audio_frame.pack(fill="x", padx=10, pady=5)

        ctk.CTkLabel(audio_frame, text="Audio Bitrate:", font=ctk.CTkFont(size=13)).pack(side="left", padx=(0, 8))
        self.audio_var = ctk.StringVar(value="128k")
        self.audio_menu = ctk.CTkOptionMenu(
            audio_frame, values=["96k", "128k", "192k", "256k"],
            variable=self.audio_var, width=100,
        )
        self.audio_menu.pack(side="left")

        # Calculated bitrate label
        self.calc_label = ctk.CTkLabel(
            self, text="", font=ctk.CTkFont(size=12), text_color="gray60",
        )
        self.calc_label.pack(fill="x", padx=15, pady=5)

        # Compress button
        self.compress_btn = ctk.CTkButton(
            self, text="Compress Video", height=40,
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._start_compress,
        )
        self.compress_btn.pack(pady=15)

    def _on_file(self, paths: list[str]):
        self.input_file = paths[0]
        info = FFProbe.get_info(self.input_file)
        self.duration = info["duration"]
        self.file_info.configure(
            text=(
                f"{Path(self.input_file).name}  |  "
                f"{_format_duration(info['duration'])}  |  "
                f"{info['size_mb']:.1f} MB  |  "
                f"{info['video_codec']} / {info['audio_codec']}"
            ),
            text_color="gray80",
        )
        self._update_calc()

    def _on_preset_change(self, value: str):
        if value == "Custom":
            self.custom_entry.pack(side="left", padx=(10, 0))
        else:
            self.custom_entry.pack_forget()
        self._update_calc()

    def _get_target_mb(self) -> float:
        preset = self.preset_var.get()
        if preset == "Custom":
            try:
                return float(self.custom_entry.get())
            except ValueError:
                return 0
        return self.PRESETS.get(preset, 25)

    def _calc_video_bitrate(self) -> int:
        """Calculate target video bitrate in kbps."""
        target_mb = self._get_target_mb()
        if self.duration <= 0 or target_mb <= 0:
            return 0
        audio_kbps = int(self.audio_var.get().replace("k", ""))
        target_bits = target_mb * 8 * 1024 * 1024
        total_kbps = target_bits / self.duration / 1024
        video_kbps = int(total_kbps - audio_kbps)
        return max(video_kbps, 50)

    def _update_calc(self):
        vbr = self._calc_video_bitrate()
        if vbr > 0 and self.duration > 0:
            self.calc_label.configure(
                text=f"Estimated video bitrate: {vbr}k  |  Target: {self._get_target_mb():.0f} MB"
            )
        else:
            self.calc_label.configure(text="")

    def _start_compress(self):
        if not self.input_file:
            messagebox.showwarning("Compress", "No video file selected.")
            return
        if not os.path.exists(self.input_file):
            messagebox.showwarning("Compress", "Selected file no longer exists.")
            return

        target_mb = self._get_target_mb()
        if target_mb <= 0:
            messagebox.showwarning("Compress", "Enter a valid target size in MB.")
            return

        video_br = f"{self._calc_video_bitrate()}k"
        audio_br = self.audio_var.get()
        output = _default_output(self.input_file, f"compressed_{int(target_mb)}mb", ".mp4")

        # Pass 1
        pass1 = [
            "ffmpeg", "-y",
            "-i", self.input_file,
            "-c:v", "libx264", "-preset", "medium",
            "-b:v", video_br,
            "-pass", "1",
            "-an",
            "-f", "mp4",
            "NUL",
        ]
        # Pass 2
        pass2 = [
            "ffmpeg", "-y",
            "-i", self.input_file,
            "-c:v", "libx264", "-preset", "medium",
            "-b:v", video_br,
            "-pass", "2",
            "-c:a", "aac", "-b:a", audio_br,
            output,
        ]

        self.app.run_two_pass_task(pass1, pass2, self.duration, lambda ok, out: self._on_complete(ok, out, output))

    def _on_complete(self, success: bool, output_text: str, output_path: str):
        # Clean up two-pass log files
        for pattern in ["ffmpeg2pass-0.log", "ffmpeg2pass-0.log.mbtree"]:
            try:
                os.remove(pattern)
            except OSError:
                pass

        if success and os.path.exists(output_path):
            size_mb = os.path.getsize(output_path) / (1024 * 1024)
            self.app.set_status(f"Compression complete! Output: {size_mb:.1f} MB")
            if messagebox.askyesno(
                "Success",
                f"Compression complete!\n{output_path}\nSize: {size_mb:.1f} MB\n\nOpen containing folder?"
            ):
                os.startfile(str(Path(output_path).parent))
        else:
            self.app.set_status("Compression failed")
            messagebox.showerror("Error", f"Compression failed.\n\n{_extract_error(output_text)}")


class ConvertTab(ctk.CTkFrame):
    """Quick format conversion between MKV and MP4."""

    def __init__(self, master, app: "VideoEditorApp"):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.input_file = ""
        self.duration = 0.0
        self._build_ui()

    def _build_ui(self):
        self.drop_zone = FileDropZone(self, on_files_selected=self._on_file)
        self.drop_zone.pack(fill="x", padx=10, pady=(10, 5))

        self.file_info = ctk.CTkLabel(
            self, text="No file selected",
            font=ctk.CTkFont(size=12), text_color="gray60",
        )
        self.file_info.pack(fill="x", padx=15, pady=(0, 10))

        # Format toggle
        format_frame = ctk.CTkFrame(self, fg_color="transparent")
        format_frame.pack(fill="x", padx=10, pady=10)

        ctk.CTkLabel(format_frame, text="Convert to:", font=ctk.CTkFont(size=14)).pack(side="left", padx=(0, 12))
        self.format_var = ctk.StringVar(value="MP4")
        self.format_toggle = ctk.CTkSegmentedButton(
            format_frame, values=["MP4", "MKV", "AVI", "MOV"],
            variable=self.format_var,
            font=ctk.CTkFont(size=13),
        )
        self.format_toggle.pack(side="left")

        # Action button
        self.convert_btn = ctk.CTkButton(
            self, text="Convert", height=40,
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._start_convert,
        )
        self.convert_btn.pack(pady=15)

    def _on_file(self, paths: list[str]):
        self.input_file = paths[0]
        info = FFProbe.get_info(self.input_file)
        self.duration = info["duration"]
        self.file_info.configure(
            text=(
                f"{Path(self.input_file).name}  |  "
                f"{_format_duration(info['duration'])}  |  "
                f"{info['size_mb']:.1f} MB  |  "
                f"{info['video_codec']} / {info['audio_codec']}"
            ),
            text_color="gray80",
        )
        # Auto-detect: if input is .mkv default to MP4 and vice versa
        ext = Path(self.input_file).suffix.lower()
        if ext == ".mkv":
            self.format_var.set("MP4")
        elif ext == ".mp4":
            self.format_var.set("MKV")

    def _start_convert(self):
        if not self.input_file:
            messagebox.showwarning("Convert", "No video file selected.")
            return
        if not os.path.exists(self.input_file):
            messagebox.showwarning("Convert", "Selected file no longer exists.")
            return

        target_ext = f".{self.format_var.get().lower()}"
        output = _default_output(self.input_file, "converted", target_ext)

        cmd = [
            "ffmpeg", "-y",
            "-i", self.input_file,
            "-c", "copy",
            output,
        ]

        self.app.run_ffmpeg_task(cmd, self.duration, lambda ok, out: self._on_complete(ok, out, output))

    def _on_complete(self, success: bool, output_text: str, output_path: str):
        if success and os.path.exists(output_path):
            size_mb = os.path.getsize(output_path) / (1024 * 1024)
            self.app.set_status(f"Conversion complete! Output: {size_mb:.1f} MB")
            if messagebox.askyesno("Success", f"Conversion complete!\n{output_path}\n\nOpen containing folder?"):
                os.startfile(str(Path(output_path).parent))
        else:
            self.app.set_status("Conversion failed")
            messagebox.showerror("Error", f"Conversion failed.\n\n{_extract_error(output_text)}")


# ============================================================
# Helpers
# ============================================================

def _extract_error(output: str) -> str:
    """Extract the most relevant error line from FFmpeg output."""
    lines = output.split("\n")
    for line in reversed(lines):
        line = line.strip()
        if any(kw in line.lower() for kw in ["error", "invalid", "no such", "failed", "not found"]):
            return line
    return "FFmpeg exited with an error. Check console log for details."


# ============================================================
# Section 6: Main Application
# ============================================================

class VideoEditorApp(ctk.CTk):
    """Video Editor — Trim, Merge, Compress, Convert."""

    def __init__(self):
        super().__init__()

        self.title(APP_NAME)
        self.geometry(WINDOW_SIZE)
        self.minsize(MIN_WIDTH, MIN_HEIGHT)

        # Shared state
        self.ffmpeg_runner: Optional[FFmpegRunner] = None
        self.is_processing = False

        self._build_ui()
        self._check_ffmpeg()

    def _build_ui(self):
        # Main container
        self.main_frame = ctk.CTkFrame(self)
        self.main_frame.pack(fill="both", expand=True, padx=12, pady=12)

        # --- Header ---
        header = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        header.pack(fill="x", padx=10, pady=(8, 0))

        ctk.CTkLabel(
            header, text=APP_NAME,
            font=ctk.CTkFont(size=24, weight="bold"),
        ).pack(side="left")

        self.ffmpeg_status = ctk.CTkLabel(
            header, text="",
            font=ctk.CTkFont(size=12),
        )
        self.ffmpeg_status.pack(side="right")

        # --- Tabview ---
        self.tabview = ctk.CTkTabview(self.main_frame, corner_radius=10)
        self.tabview.pack(fill="both", expand=True, padx=5, pady=5)

        tab_trim = self.tabview.add("Trim")
        tab_merge = self.tabview.add("Merge")
        tab_compress = self.tabview.add("Compress")
        tab_convert = self.tabview.add("Convert")

        self.trim_tab = TrimTab(tab_trim, self)
        self.trim_tab.pack(fill="both", expand=True)

        self.merge_tab = MergeTab(tab_merge, self)
        self.merge_tab.pack(fill="both", expand=True)

        self.compress_tab = CompressTab(tab_compress, self)
        self.compress_tab.pack(fill="both", expand=True)

        self.convert_tab = ConvertTab(tab_convert, self)
        self.convert_tab.pack(fill="both", expand=True)

        # --- Bottom bar ---
        bottom = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        bottom.pack(fill="x", padx=10, pady=(5, 2))

        # Status + cancel row
        status_row = ctk.CTkFrame(bottom, fg_color="transparent")
        status_row.pack(fill="x")

        self.status_label = ctk.CTkLabel(
            status_row, text="Ready",
            font=ctk.CTkFont(size=13), anchor="w",
        )
        self.status_label.pack(side="left", fill="x", expand=True)

        self.cancel_btn = ctk.CTkButton(
            status_row, text="Cancel", width=80, height=28,
            fg_color="firebrick", hover_color="darkred",
            font=ctk.CTkFont(size=12),
            command=self._cancel,
        )
        # Hidden by default

        # Progress bar
        self.progress_bar = ctk.CTkProgressBar(bottom, height=18, corner_radius=6)
        self.progress_bar.pack(fill="x", pady=(5, 0))
        self.progress_bar.set(0)

        # Console log
        self.console = ConsoleLog(self.main_frame)
        self.console.pack(fill="x", padx=10, pady=(4, 8))

    def _check_ffmpeg(self):
        """Check if FFmpeg and FFprobe are available in PATH."""
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        if ffmpeg and ffprobe:
            self.ffmpeg_status.configure(text="FFmpeg: Ready", text_color="green")
        else:
            missing = []
            if not ffmpeg:
                missing.append("ffmpeg")
            if not ffprobe:
                missing.append("ffprobe")
            self.ffmpeg_status.configure(
                text=f"Missing: {', '.join(missing)}",
                text_color="red",
            )

    def set_status(self, text: str):
        self.status_label.configure(text=text)

    def _update_progress(self, percent: float):
        self.progress_bar.set(percent / 100)
        self.set_status(f"Processing... {percent:.0f}%")

    def _set_processing(self, active: bool):
        """Enable/disable UI during processing."""
        self.is_processing = active
        state = "disabled" if active else "normal"

        self.trim_tab.trim_btn.configure(state=state)
        self.merge_tab.merge_btn.configure(state=state)
        self.compress_tab.compress_btn.configure(state=state)
        self.convert_tab.convert_btn.configure(state=state)

        if active:
            self.cancel_btn.pack(side="right", padx=(10, 0))
            self.progress_bar.set(0)
            self.set_status("Processing...")
        else:
            self.cancel_btn.pack_forget()

    def _cancel(self):
        if self.ffmpeg_runner:
            self.ffmpeg_runner.cancel()
            self.set_status("Cancelling...")

    def run_ffmpeg_task(
        self,
        cmd: list[str],
        total_duration: float,
        on_complete: Callable[[bool, str], None],
    ):
        """Run a single FFmpeg command in a background thread."""
        def worker():
            runner = FFmpegRunner(
                on_progress=lambda p: self.after(0, lambda: self._update_progress(p)),
                on_log=lambda line: self.after(0, lambda: self.console.log(line)),
            )
            self.ffmpeg_runner = runner
            self.after(0, lambda: self.console.log_command(cmd))
            success, output = runner.run(cmd, total_duration)

            def finish():
                self._set_processing(False)
                if runner.cancelled:
                    self.set_status("Cancelled")
                else:
                    self.progress_bar.set(1.0 if success else 0)
                    on_complete(success, output)

            self.after(0, finish)

        self._set_processing(True)
        threading.Thread(target=worker, daemon=True).start()

    def run_two_pass_task(
        self,
        pass1_cmd: list[str],
        pass2_cmd: list[str],
        total_duration: float,
        on_complete: Callable[[bool, str], None],
    ):
        """Run two-pass encoding: pass 1 = 0-50%, pass 2 = 50-100%."""
        def worker():
            all_output = []

            # --- Pass 1 ---
            runner1 = FFmpegRunner(
                on_progress=lambda p: self.after(0, lambda: self._update_progress(p / 2)),
                on_log=lambda line: self.after(0, lambda: self.console.log(line)),
            )
            self.ffmpeg_runner = runner1
            self.after(0, lambda: self.console.log(f"\n--- Pass 1/2 ---"))
            self.after(0, lambda: self.console.log_command(pass1_cmd))
            ok1, out1 = runner1.run(pass1_cmd, total_duration)
            all_output.append(out1)

            if not ok1 or runner1.cancelled:
                def finish():
                    self._set_processing(False)
                    if runner1.cancelled:
                        self.set_status("Cancelled")
                    else:
                        on_complete(False, "\n".join(all_output))
                self.after(0, finish)
                return

            # --- Pass 2 ---
            runner2 = FFmpegRunner(
                on_progress=lambda p: self.after(0, lambda: self._update_progress(50 + p / 2)),
                on_log=lambda line: self.after(0, lambda: self.console.log(line)),
            )
            self.ffmpeg_runner = runner2
            self.after(0, lambda: self.console.log(f"\n--- Pass 2/2 ---"))
            self.after(0, lambda: self.console.log_command(pass2_cmd))
            ok2, out2 = runner2.run(pass2_cmd, total_duration)
            all_output.append(out2)

            def finish():
                self._set_processing(False)
                if runner2.cancelled:
                    self.set_status("Cancelled")
                else:
                    self.progress_bar.set(1.0 if ok2 else 0)
                    on_complete(ok2, "\n".join(all_output))

            self.after(0, finish)

        self._set_processing(True)
        threading.Thread(target=worker, daemon=True).start()


# ============================================================
# Section 7: Entry Point
# ============================================================

def main():
    app = VideoEditorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
