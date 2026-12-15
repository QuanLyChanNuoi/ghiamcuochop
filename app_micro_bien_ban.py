import os
import json
import queue
import re
import hashlib
import ctypes
import threading
import tkinter as tk
import urllib.request
import wave
import tempfile
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

import numpy as np
import sounddevice as sd
from app_version import APP_VERSION


REPOSITORY = "QuanLyChanNuoi/ghiamcuochop"


class MeetingApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Trợ lý Ghi âm & Biên bản Họp")
        self.root.geometry("1160x780")
        self.root.minsize(900, 650)
        self.recording = False
        self.recorded_chunks = []
        self.stream = None
        self.audio_path = None
        self.recording_started_at = None
        self.audio_levels = deque([0.0] * 48, maxlen=48)
        self.audio_level_queue = queue.Queue(maxsize=1)
        self.current_audio_level = 0.0
        self.update_checking = False
        self._configure_styles()
        self._build_ui()
        self.root.after(80, self._update_audio_visuals)
        self.root.after(1200, self.check_for_updates)

    def _configure_styles(self):
        self.root.configure(bg="#F3F6FB")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background="#F3F6FB")
        style.configure("Card.TFrame", background="#FFFFFF")
        style.configure("TLabel", background="#F3F6FB", foreground="#172B4D",
                        font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#FFFFFF",
                        foreground="#172B4D", font=("Segoe UI", 10))
        style.configure("Title.TLabel", background="#F3F6FB",
                        foreground="#14213D", font=("Segoe UI", 20, "bold"))
        style.configure("Section.TLabel", background="#FFFFFF",
                        foreground="#172B4D", font=("Segoe UI", 12, "bold"))
        style.configure("Muted.TLabel", background="#FFFFFF",
                        foreground="#6B7A90", font=("Segoe UI", 9))
        style.configure("Status.TLabel", background="#FFFFFF",
                        foreground="#2563EB", font=("Segoe UI", 10, "bold"))
        style.configure("TEntry", padding=(9, 8), fieldbackground="#F8FAFC",
                        foreground="#172B4D")
        style.configure("TCombobox", padding=(8, 7), fieldbackground="#F8FAFC")
        style.configure("TButton", padding=(12, 9), font=("Segoe UI", 10, "bold"))
        style.configure("Accent.TButton", background="#2563EB", foreground="#FFFFFF")
        style.map("Accent.TButton",
                  background=[("active", "#1D4ED8"), ("disabled", "#A9BDEB")],
                  foreground=[("disabled", "#F8FAFC")])
        style.configure("Stop.TButton", background="#E5484D", foreground="#FFFFFF")
        style.map("Stop.TButton", background=[("active", "#C9363B")])
        style.configure("Secondary.TButton", background="#EAF0FB",
                        foreground="#23406B")
        style.map("Secondary.TButton",
                  background=[("active", "#DCE7FA"), ("disabled", "#F1F4F9")])

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=(24, 20))
        main.pack(fill="both", expand=True)
        header = ttk.Frame(main)
        header.pack(fill="x")
        ttk.Label(header, text="TRỢ LÝ CUỘC HỌP",
                  font=("Segoe UI", 9, "bold"), foreground="#2563EB").pack(
                      side="left", anchor="s", pady=(0, 4))
        ttk.Label(header, text="  •  Ghi âm & biên bản",
                  font=("Segoe UI", 9), foreground="#72819A").pack(
                      side="left", anchor="s", pady=(0, 4))
        ttk.Label(header, text="●  XỬ LÝ CỤC BỘ",
                  font=("Segoe UI", 9, "bold"), foreground="#138A64").pack(
                      side="right", anchor="s", pady=(0, 4))
        self.update_status_var = tk.StringVar(value=f"Phiên bản v{APP_VERSION}")
        ttk.Label(header, textvariable=self.update_status_var,
                  font=("Segoe UI", 9), foreground="#72819A").pack(
                      side="right", anchor="s", padx=(8, 12), pady=(0, 4))
        self.update_button = ttk.Button(
            header, text="Kiểm tra cập nhật", style="Secondary.TButton",
            command=lambda: self.check_for_updates(manual=True))
        self.update_button.pack(side="right", padx=(0, 12))
        ttk.Label(main, text="Không gian làm việc",
                  style="Title.TLabel").pack(anchor="w", pady=(5, 14))

        meeting_card = ttk.Frame(main, style="Card.TFrame", padding=(16, 13))
        meeting_card.pack(fill="x", pady=(0, 12))
        ttk.Label(meeting_card, text="TÊN CUỘC HỌP", style="Muted.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 16))
        self.meeting_title_var = tk.StringVar(value="Cuộc họp mới")
        self.meeting_title_entry = ttk.Entry(
            meeting_card, textvariable=self.meeting_title_var, font=("Segoe UI", 11))
        self.meeting_title_entry.grid(row=1, column=0, sticky="ew", padx=(0, 20))
        ttk.Label(meeting_card, text="NGÀY TẠO", style="Muted.TLabel").grid(
            row=0, column=1, sticky="w")
        ttk.Label(meeting_card, text=datetime.now().strftime("%d/%m/%Y"),
                  style="Card.TLabel", font=("Segoe UI", 10, "bold")).grid(
                      row=1, column=1, sticky="w")
        meeting_card.columnconfigure(0, weight=1)

        controls = ttk.Frame(main, style="Card.TFrame", padding=(16, 12))
        controls.pack(fill="x", pady=(0, 12))
        ttk.Label(controls, text="Mô hình", style="Muted.TLabel").grid(
            row=0, column=0, padx=(0, 8), sticky="w")
        self.model_var = tk.StringVar(value="small")
        ttk.Combobox(controls, textvariable=self.model_var,
                     values=["tiny", "base", "small", "medium"], width=10,
                     state="readonly").grid(row=0, column=1)
        ttk.Label(controls, text="Thiết bị", style="Muted.TLabel").grid(
            row=0, column=2, padx=(20, 8), sticky="w")
        self.device_var = tk.StringVar(value="cpu")
        ttk.Combobox(controls, textvariable=self.device_var,
                     values=["cpu", "cuda"], width=8,
                     state="readonly").grid(row=0, column=3)
        self.record_button = ttk.Button(
            controls, text="●  Bắt đầu ghi âm", style="Accent.TButton",
            command=self.toggle_recording)
        self.record_button.grid(row=0, column=4, padx=(20, 8))
        self.transcribe_button = ttk.Button(
            controls, text="Chuyển thành văn bản", style="Secondary.TButton",
            command=self.transcribe, state="disabled")
        self.transcribe_button.grid(row=0, column=5)

        workspace = ttk.Frame(main)
        workspace.pack(fill="both", expand=True)
        workspace.columnconfigure(0, weight=1, minsize=290)
        workspace.columnconfigure(1, weight=2, minsize=380)
        workspace.rowconfigure(0, weight=1)

        audio_card = ttk.Frame(workspace, style="Card.TFrame", padding=16)
        audio_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(audio_card, text="Âm thanh trực tiếp",
                  style="Section.TLabel").pack(anchor="w")
        ttk.Label(audio_card, text="Theo dõi tín hiệu micro theo thời gian thực",
                  style="Muted.TLabel").pack(anchor="w", pady=(3, 12))
        self.waveform = tk.Canvas(audio_card, height=170, bg="#F6F9FF",
                                  highlightthickness=0, bd=0)
        self.waveform.pack(fill="x", expand=True)
        self.waveform.bind("<Configure>", lambda _event: self._draw_waveform())
        self.recording_status_var = tk.StringVar(value="Sẵn sàng ghi âm")
        self.recording_status_label = ttk.Label(
            audio_card, textvariable=self.recording_status_var,
            style="Status.TLabel")
        self.recording_status_label.pack(anchor="w", pady=(12, 0))
        self.timer_var = tk.StringVar(value="00:00")
        ttk.Label(audio_card, textvariable=self.timer_var,
                  style="Card.TLabel", font=("Segoe UI", 22, "bold")).pack(
                      anchor="w", pady=(3, 14))
        ttk.Separator(audio_card).pack(fill="x", pady=(0, 12))
        ttk.Label(audio_card, text="NGƯỜI ĐANG NÓI",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 6))
        self.speaker_var = tk.StringVar(value="Chưa xác định")
        self.speaker_combo = ttk.Combobox(
            audio_card, textvariable=self.speaker_var, values=["Chưa xác định"],
            font=("Segoe UI", 10))
        self.speaker_combo.pack(fill="x")
        self.speaker_combo.bind("<<ComboboxSelected>>", self._speaker_changed)
        self.speaker_combo.bind("<KeyRelease>", self._speaker_changed)
        ttk.Label(
            audio_card,
            text="Chọn hoặc nhập tên để gắn nhãn thủ công. "
                 "Ứng dụng chưa tự nhận diện danh tính người nói.",
            style="Muted.TLabel", wraplength=290, justify="left").pack(
                anchor="w", pady=(8, 0))

        transcript_card = ttk.Frame(workspace, style="Card.TFrame", padding=16)
        transcript_card.grid(row=0, column=1, sticky="nsew")
        transcript_header = ttk.Frame(transcript_card, style="Card.TFrame")
        transcript_header.pack(fill="x", pady=(0, 10))
        ttk.Label(transcript_header, text="Bản chép lời",
                  style="Section.TLabel").pack(side="left")
        ttk.Label(transcript_header, text="Có thể chỉnh sửa",
                  style="Muted.TLabel").pack(side="right", anchor="s")
        text_frame = ttk.Frame(transcript_card, style="Card.TFrame")
        text_frame.pack(fill="both", expand=True)
        text_scroll = ttk.Scrollbar(text_frame)
        text_scroll.pack(side="right", fill="y")
        self.text = tk.Text(
            text_frame, wrap="word", font=("Segoe UI", 11), undo=True,
            padx=14, pady=12, relief="flat", borderwidth=0,
            background="#F8FAFC", foreground="#26364D",
            insertbackground="#2563EB", yscrollcommand=text_scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        text_scroll.config(command=self.text.yview)

        bottom = ttk.Frame(main)
        bottom.pack(fill="x", pady=(12, 0))
        self.status_var = tk.StringVar(value="Sẵn sàng")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left")
        ttk.Button(bottom, text="Tạo biên bản", style="Secondary.TButton",
                   command=self.create_minutes).pack(side="right", padx=(8, 0))
        ttk.Button(bottom, text="Lưu văn bản", style="Accent.TButton",
                   command=self.save_text).pack(side="right")

    def check_for_updates(self, manual=False):
        if self.update_checking:
            return
        self.update_checking = True
        self.update_button.config(state="disabled")
        self.update_status_var.set("Đang kiểm tra phiên bản...")
        threading.Thread(
            target=self._check_for_updates_worker, args=(manual,), daemon=True
        ).start()

    def _check_for_updates_worker(self, manual):
        url = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
        request = urllib.request.Request(
            url, headers={"Accept": "application/vnd.github+json",
                          "User-Agent": "GhiAmCuocHop"})
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                release = json.loads(response.read().decode("utf-8"))
            match = re.fullmatch(
                r"v?(\d+)\.(\d+)\.(\d+)", release.get("tag_name", ""))
            if not match:
                raise ValueError("Thẻ phiên bản GitHub không đúng định dạng.")
            latest_version = tuple(map(int, match.groups()))
            installer_asset = next(
                (
                    asset for asset in release.get("assets", [])
                    if asset.get("name") == "TroLyBienBanHop-Setup.exe"
                ),
                None,
            )
            if not installer_asset:
                raise ValueError("Bản phát hành không có gói cài đặt.")
            installer_url = installer_asset.get("browser_download_url")
            if not installer_url:
                raise ValueError("Không tìm thấy đường dẫn tải gói cài đặt.")
            installer_digest = installer_asset.get("digest")
            self.root.after(
                0, lambda: self._finish_update_check(
                    latest_version, installer_url, installer_digest, manual, None))
        except Exception as exc:
            self.root.after(
                0, lambda error=str(exc): self._finish_update_check(
                    None, None, None, manual, error))

    def _finish_update_check(
            self, latest_version, installer_url, installer_digest, manual, error):
        self.update_checking = False
        self.update_button.config(state="normal")
        if error:
            self.update_status_var.set("Không kiểm tra được phiên bản")
            if manual:
                messagebox.showerror(
                    "Không thể kiểm tra cập nhật",
                    f"Không thể lấy thông tin phiên bản từ GitHub.\n{error}")
            return

        current_version = tuple(map(int, APP_VERSION.split(".")))
        latest_label = ".".join(map(str, latest_version))
        if latest_version > current_version:
            self.update_status_var.set(f"Có phiên bản mới · v{latest_label}")
            if messagebox.askyesno(
                    "Có phiên bản mới",
                    f"Đã có phiên bản v{latest_label} "
                    f"(phiên bản hiện tại: v{APP_VERSION}).\n\n"
                    "Tải và cài đặt bản cập nhật tự động?"):
                self.download_and_install_update(
                    installer_url, installer_digest, latest_label)
        else:
            self.update_status_var.set(f"Đang dùng phiên bản mới nhất · v{APP_VERSION}")
            if manual:
                messagebox.showinfo(
                    "Đã cập nhật",
                    f"Bạn đang sử dụng phiên bản mới nhất (v{APP_VERSION}).")

    def download_and_install_update(
            self, installer_url, installer_digest, latest_label):
        if os.name != "nt":
            messagebox.showerror(
                "Không hỗ trợ",
                "Tính năng tự cài cập nhật chỉ hỗ trợ trên Windows.")
            return

        self.update_checking = True
        self.update_button.config(state="disabled")
        self.update_status_var.set("Đang tải bản cập nhật...")
        threading.Thread(
            target=self._download_and_install_worker,
            args=(installer_url, installer_digest, latest_label),
            daemon=True,
        ).start()

    def _download_and_install_worker(
            self, installer_url, installer_digest, latest_label):
        installer_path = None
        try:
            request = urllib.request.Request(
                installer_url,
                headers={"Accept": "application/octet-stream",
                         "User-Agent": "GhiAmCuocHop"},
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                temp_file = tempfile.NamedTemporaryFile(
                    prefix=f"TroLyBienBanHop-v{latest_label}-",
                    suffix=".exe",
                    delete=False,
                )
                installer_path = temp_file.name
                sha256 = hashlib.sha256()
                with temp_file:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        temp_file.write(chunk)
                        sha256.update(chunk)

            if installer_digest:
                expected_digest = str(installer_digest).lower()
                if expected_digest.startswith("sha256:"):
                    expected_digest = expected_digest.split(":", 1)[1]
                if sha256.hexdigest().lower() != expected_digest:
                    raise ValueError("Tệp cập nhật không khớp mã kiểm tra.")

            self.root.after(
                0,
                lambda: self._launch_installer(installer_path),
            )
        except Exception as exc:
            if installer_path:
                try:
                    os.unlink(installer_path)
                except OSError:
                    pass
            self.root.after(
                0,
                lambda error=str(exc): self._finish_update_download(error),
            )

    def _launch_installer(self, installer_path):
        self.update_status_var.set("Đang khởi động trình cài đặt...")
        try:
            parameters = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS"
            result = ctypes.windll.shell32.ShellExecuteW(
                None,
                "runas",
                installer_path,
                parameters,
                None,
                1,
            )
            if result <= 32:
                raise OSError(
                    f"Windows không thể khởi động trình cài đặt (mã {result}).")
        except Exception as exc:
            try:
                os.unlink(installer_path)
            except OSError:
                pass
            self._finish_update_download(
                f"Không thể khởi động trình cài đặt.\n{exc}")
            return

        self.root.after(500, self.root.destroy)

    def _finish_update_download(self, error):
        self.update_checking = False
        self.update_button.config(state="normal")
        self.update_status_var.set("Cập nhật không thành công")
        messagebox.showerror(
            "Không thể cập nhật",
            f"Không thể tải hoặc cài đặt bản cập nhật.\n{error}",
        )

    def toggle_recording(self):
        if self.recording:
            self.recording = False
            if self.stream:
                self.stream.stop()
                self.stream.close()
            self.recording_started_at = None
            self.record_button.config(text="●  Bắt đầu ghi âm",
                                      style="Accent.TButton")
            self.save_recording()
            self.recording_status_var.set("Đã hoàn tất ghi âm")
            self.status_var.set("Đã dừng ghi âm")
            self.transcribe_button.config(state="normal")
            return
        self.recorded_chunks = []
        self.audio_path = None
        self.current_audio_level = 0.0
        self.audio_levels.clear()
        self.audio_levels.extend([0.0] * self.audio_levels.maxlen)
        try:
            self.stream = sd.InputStream(
                samplerate=16000, channels=1, dtype="float32",
                callback=self._audio_callback)
            self.stream.start()
        except Exception as exc:
            messagebox.showerror("Không thể mở micro", str(exc))
            return
        self.recording = True
        self.recording_started_at = datetime.now()
        self.timer_var.set("00:00")
        self.record_button.config(text="■  Dừng ghi âm", style="Stop.TButton")
        self.transcribe_button.config(state="disabled")
        self.recording_status_var.set("Micro đang hoạt động · 16 kHz")
        self.status_var.set("Đang ghi âm...")
        self._update_recording_timer()

    def _audio_callback(self, indata, frames, time, status):
        if status:
            return
        if self.recording:
            self.recorded_chunks.append(indata.copy())
            level = float(np.sqrt(np.mean(np.square(indata))))
            try:
                self.audio_level_queue.put_nowait(level)
            except queue.Full:
                try:
                    self.audio_level_queue.get_nowait()
                except queue.Empty:
                    pass
                self.audio_level_queue.put_nowait(level)

    def _update_audio_visuals(self):
        try:
            while True:
                self.current_audio_level = self.audio_level_queue.get_nowait()
        except queue.Empty:
            pass
        self.audio_levels.append(self.current_audio_level if self.recording else 0.0)
        if self.recording:
            if self.current_audio_level > 0.025:
                speaker = self.speaker_var.get().strip()
                if speaker and speaker != "Chưa xác định":
                    self.recording_status_var.set(f"Đang nói · {speaker}")
                else:
                    self.recording_status_var.set("Đang có tiếng nói")
            else:
                self.recording_status_var.set("Đang chờ âm thanh")
        self._draw_waveform()
        self.root.after(80, self._update_audio_visuals)

    def _draw_waveform(self):
        if not hasattr(self, "waveform"):
            return
        canvas = self.waveform
        canvas.delete("all")
        width = max(canvas.winfo_width(), 2)
        height = max(canvas.winfo_height(), 2)
        center = height / 2
        canvas.create_line(12, center, width - 12, center, fill="#DCE6F5")
        count = len(self.audio_levels)
        slot = (width - 32) / count
        bar_width = max(2, min(5, slot * 0.54))
        for index, level in enumerate(self.audio_levels):
            x = 16 + index * slot + slot / 2
            amplitude = min(center - 12, max(2, level * height * 3.2))
            color = "#2563EB" if level > 0.025 else "#9DB8E8"
            canvas.create_line(x, center - amplitude, x, center + amplitude,
                               fill=color, width=bar_width, capstyle=tk.ROUND)

    def _update_recording_timer(self):
        if not self.recording or not self.recording_started_at:
            return
        elapsed = int((datetime.now() - self.recording_started_at).total_seconds())
        self.timer_var.set(f"{elapsed // 60:02d}:{elapsed % 60:02d}")
        self.root.after(1000, self._update_recording_timer)

    def _speaker_changed(self, _event=None):
        speaker = self.speaker_var.get().strip()
        if speaker and speaker != "Chưa xác định":
            values = list(self.speaker_combo.cget("values"))
            if speaker not in values:
                self.speaker_combo.configure(values=values + [speaker])

    def save_recording(self):
        if not self.recorded_chunks:
            messagebox.showwarning("Không có dữ liệu", "Chưa ghi được dữ liệu âm thanh.")
            return
        output_dir = os.path.join(os.path.expanduser("~"), "BienBanHop")
        os.makedirs(output_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.audio_path = os.path.join(output_dir, f"ghi-am-{stamp}.wav")
        audio = np.concatenate(self.recorded_chunks, axis=0)
        pcm = (np.clip(audio[:, 0], -1.0, 1.0) * 32767).astype(np.int16)
        with wave.open(self.audio_path, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(pcm.tobytes())

    def transcribe(self):
        if not self.audio_path or not os.path.exists(self.audio_path):
            messagebox.showwarning("Thiếu bản ghi", "Hãy ghi âm trước.")
            return
        self.transcribe_button.config(state="disabled")
        self.status_var.set("Đang tải mô hình và chuyển văn bản...")
        model_name = self.model_var.get()
        device = self.device_var.get()
        threading.Thread(
            target=self._transcribe_worker,
            args=(model_name, device), daemon=True).start()

    def _transcribe_worker(self, model_name, device):
        try:
            from faster_whisper import WhisperModel
            model = WhisperModel(
                model_name, device=device,
                compute_type="float16" if device == "cuda" else "int8")
            segments, _ = model.transcribe(
                self.audio_path, language="vi", beam_size=5)
            text = "\n".join(
                segment.text.strip() for segment in segments
                if segment.text.strip())
            self.root.after(0, lambda: self._set_transcription(text))
        except Exception as exc:
            self.root.after(0, lambda: self._transcribe_error(str(exc)))

    def _set_transcription(self, text):
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.status_var.set("Đã chuyển thành văn bản")
        self.transcribe_button.config(state="normal")

    def _transcribe_error(self, error):
        messagebox.showerror("Không thể chuyển văn bản", error)
        self.status_var.set("Chuyển văn bản thất bại")
        self.transcribe_button.config(state="normal")

    def create_minutes(self):
        source = self.text.get("1.0", "end").strip()
        if not source:
            messagebox.showwarning("Chưa có nội dung", "Hãy ghi âm và chuyển văn bản trước.")
            return
        now = datetime.now().strftime("%d/%m/%Y %H:%M")
        meeting_title = self.meeting_title_var.get().strip() or "Cuộc họp mới"
        minutes = (
            f"BIÊN BẢN CUỘC HỌP: {meeting_title}\n"
            f"Thời gian: {now}\n\n"
            "I. NỘI DUNG\n"
            f"{source}\n\n"
            "II. Ý KIẾN CẦN THẢO LUẬN\n"
            "- Bổ sung các vấn đề chưa thống nhất.\n"
            "- Xác nhận trách nhiệm và thời hạn thực hiện.\n\n"
            "III. KẾT LUẬN\n"
            "- ................................................................\n"
            "- Người lập biên bản: ........................................\n"
        )
        self.text.delete("1.0", "end")
        self.text.insert("1.0", minutes)
        self.status_var.set("Đã tạo mẫu biên bản")

    def save_text(self):
        content = self.text.get("1.0", "end").strip()
        if not content:
            messagebox.showwarning("Chưa có nội dung", "Không có văn bản để lưu.")
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = filedialog.asksaveasfilename(
            initialdir=os.path.join(os.path.expanduser("~"), "BienBanHop"),
            initialfile=f"bien-ban-hop-{stamp}.txt",
            defaultextension=".txt",
            filetypes=[("Văn bản", "*.txt")])
        if not path:
            return
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        self.status_var.set(f"Đã lưu: {path}")


if __name__ == "__main__":
    root = tk.Tk()
    MeetingApp(root)
    root.mainloop()
