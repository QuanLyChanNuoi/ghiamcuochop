import os
import threading
import tkinter as tk
import wave
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

import numpy as np
import sounddevice as sd


class MeetingApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Trợ lý Ghi âm & Biên bản Họp")
        self.root.geometry("980x680")
        self.root.minsize(820, 560)
        self.recording = False
        self.recorded_chunks = []
        self.stream = None
        self.audio_path = None
        self._build_ui()

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)
        header = ttk.Frame(main)
        header.pack(fill="x")
        ttk.Label(header, text="Trợ lý Ghi âm & Biên bản Họp",
                  font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Label(header, text="Chạy offline",
                  foreground="#1677ff").pack(side="right")

        controls = ttk.LabelFrame(main, text="Điều khiển", padding=12)
        controls.pack(fill="x", pady=(12, 8))
        ttk.Label(controls, text="Mô hình:").grid(row=0, column=0, padx=(0, 8))
        self.model_var = tk.StringVar(value="small")
        ttk.Combobox(controls, textvariable=self.model_var,
                     values=["tiny", "base", "small", "medium"], width=12,
                     state="readonly").grid(row=0, column=1)
        ttk.Label(controls, text="Thiết bị:").grid(row=0, column=2, padx=(16, 8))
        self.device_var = tk.StringVar(value="cpu")
        ttk.Combobox(controls, textvariable=self.device_var,
                     values=["cpu", "cuda"], width=8,
                     state="readonly").grid(row=0, column=3)
        self.record_button = ttk.Button(
            controls, text="Bắt đầu ghi âm", command=self.toggle_recording)
        self.record_button.grid(row=0, column=4, padx=(16, 8))
        self.transcribe_button = ttk.Button(
            controls, text="Chuyển thành văn bản",
            command=self.transcribe, state="disabled")
        self.transcribe_button.grid(row=0, column=5)

        ttk.Label(main, text="Nội dung").pack(anchor="w")
        self.text = tk.Text(main, wrap="word", font=("Segoe UI", 11),
                            undo=True, padx=10, pady=8)
        self.text.pack(fill="both", expand=True, pady=(4, 8))

        bottom = ttk.Frame(main)
        bottom.pack(fill="x")
        self.status_var = tk.StringVar(value="Sẵn sàng")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left")
        ttk.Button(bottom, text="Tạo biên bản",
                   command=self.create_minutes).pack(side="right", padx=(8, 0))
        ttk.Button(bottom, text="Lưu văn bản",
                   command=self.save_text).pack(side="right")

    def toggle_recording(self):
        if self.recording:
            self.recording = False
            if self.stream:
                self.stream.stop()
                self.stream.close()
            self.record_button.config(text="Bắt đầu ghi âm")
            self.save_recording()
            self.status_var.set("Đã dừng ghi âm")
            self.transcribe_button.config(state="normal")
            return
        self.recorded_chunks = []
        try:
            self.stream = sd.InputStream(
                samplerate=16000, channels=1, dtype="float32",
                callback=self._audio_callback)
            self.stream.start()
        except Exception as exc:
            messagebox.showerror("Không thể mở micro", str(exc))
            return
        self.recording = True
        self.record_button.config(text="Dừng ghi âm")
        self.transcribe_button.config(state="disabled")
        self.status_var.set("Đang ghi âm...")

    def _audio_callback(self, indata, frames, time, status):
        if status:
            return
        if self.recording:
            self.recorded_chunks.append(indata.copy())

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
        threading.Thread(target=self._transcribe_worker, daemon=True).start()

    def _transcribe_worker(self):
        try:
            from faster_whisper import WhisperModel
            device = self.device_var.get()
            model = WhisperModel(
                self.model_var.get(), device=device,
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
        minutes = (
            "BIÊN BẢN CUỘC HỌP\n"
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
