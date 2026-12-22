"""Giao diện Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi (CustomTkinter).

Bố cục 3 cột phục vụ đúng luồng họp thật:
- Trái: thư viện cuộc họp + thông tin biên bản (thành phần, chương trình).
- Giữa: ghi âm, sóng âm, người đang nói và transcript hiện trực tiếp.
- Phải: biên bản trực tiếp tự cập nhật song song (quyết định, việc cần
  làm, tóm tắt, thống kê) ngay trong lúc cuộc họp đang diễn ra.
"""
from __future__ import annotations

import copy
import os
import queue
import shutil
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox

import customtkinter as ctk

from . import ai_summary, exporter, gemini_live, gemini_models, online_ai, updater
from .auto_rewrite import AutoRewriteState, should_auto_rewrite
from .audio import (
    AudioImportError,
    LevelMeter,
    Player,
    Recorder,
    import_filetypes,
    list_input_devices,
    normalize_to_wav,
)
from .diarization import OnlineDiarizer
from .display import (
    column_min_widths,
    compute_ui_layout,
    compute_ui_scale,
    scaled_dialog_size,
)
from .minutes import TEMPLATES, build_live_minutes, extractive_summary, render_minutes_text
from .models import Meeting, Segment, format_clock
from .settings import (
    APP_HOME,
    APP_NAME,
    AUTHOR_LINE,
    COPYRIGHT_LINE,
    Settings,
    load_settings,
    save_settings,
)
from .storage import MeetingStore
from .transcriber import (
    MODELS,
    ModelManager,
    StreamingTranscriber,
    TranscriptionCancelled,
    assign_speakers,
    transcribe_file,
)

try:
    from app_version import APP_VERSION
except Exception:  # chạy thử ngoài thư mục gốc repo
    APP_VERSION = "1.0.0"

# Bảng màu hiện đại kiểu app ghi âm: nền navy/tím sâu, điểm nhấn tím
# violet + teal, đỏ ghi âm ấm. Mọi màu là cặp (giao diện sáng, tối) để
# CustomTkinter tự đổi theo chế độ; chữ luôn đủ tương phản để đọc rõ.
BG = ("#EDF0F9", "#0B0F1F")            # nền cửa sổ
CARD = ("#FFFFFF", "#151B31")          # thẻ chính
CARD_ALT = ("#F4F6FD", "#1C2440")      # bề mặt phụ / ô nhập
BORDER = ("#D9DFF2", "#2A3358")        # viền thẻ
TEXT = ("#161E38", "#EDF0FF")          # chữ chính
MUTED = ("#55607E", "#A7B0CC")         # chữ phụ
BTN_SOFT = ("#E4E8F7", "#232C4E")      # nút phụ
BTN_HOVER = ("#D3DAF2", "#2C3763")     # nút phụ khi rê chuột
ACCENT = ("#5B3DF0", "#7C5CFC")        # tím violet chủ đạo
ACCENT_HOVER = ("#4A2ED6", "#7A58F5")
ACCENT_SOFT = ("#E7E1FF", "#2A2150")   # nền nhấn nhạt (huy hiệu, sóng âm)
TEAL = ("#0B8A76", "#2DD4BF")          # điểm nhấn phụ
RECORD_RED = "#F04452"                 # đỏ ghi âm ấm
RECORD_HOVER = "#D92D3E"
RECORD_RING = ("#FFD9DE", "#4A1F2E")    # vòng hào quang quanh nút ghi
AMBER = ("#B45309", "#F5A524")         # cảnh báo / đánh dấu mốc
AMBER_BG = ("#FFF3E0", "#3A2A10")
GREEN = ("#0B7A55", "#34D399")         # hoàn tất / xử lý cục bộ
from .diarization import SPEAKER_PALETTE as SPEAKER_COLORS
QUALITY_LABELS = {"fast": "Nhanh", "balanced": "Cân bằng", "accurate": "Chính xác"}
DEVICE_LABELS = {"cpu": "CPU", "cuda": "GPU (CUDA)"}


def _font(size=13, bold=False):
    return ctk.CTkFont(family="Segoe UI", size=size,
                       weight="bold" if bold else "normal")


class MeetingApp:
    def __init__(self, root: ctk.CTk) -> None:
        self.root = root
        self.settings: Settings = load_settings()
        ctk.set_appearance_mode(self.settings.theme)
        ctk.set_default_color_theme("blue")
        self.root.title(APP_NAME)
        self._set_window_icon()
        # Mở app ở giữa màn hình với cửa sổ mục tiêu 50% x 50% màn
        # hình (tối thiểu 1024x600 để 3 cột còn dùng được), không
        # phóng to tối đa. Tỷ lệ giao diện suy ra từ kích thước cửa
        # sổ và phải đặt trước khi dựng widget; khi người dùng tự
        # phóng to/thu nhỏ cửa sổ, _on_root_configure sẽ chỉnh lại
        # tỷ lệ theo kích thước mới.
        self.screen_width = self.root.winfo_screenwidth()
        self.screen_height = self.root.winfo_screenheight()
        layout = compute_ui_layout(self.screen_width, self.screen_height)
        self.ui_scale = layout.scale
        self._main_frame = None
        self._resize_after = None
        self._pending_window_size = (layout.width, layout.height)
        ctk.set_widget_scaling(self.ui_scale)
        self.root.geometry(layout.geometry)
        self.root.minsize(layout.min_width, layout.min_height)

        self.store = MeetingStore()
        self.models = ModelManager()
        self.level_meter = LevelMeter()
        self.events: queue.Queue = queue.Queue()
        self.recorder = Recorder(
            on_utterance=self._on_utterance,
            on_level=self.level_meter.push,
            speaker_provider=lambda: (self._manual_speaker_override
                                      if self.settings.auto_diarization
                                      else self.current_speaker),
            on_audio_chunk=self._on_audio_chunk,
        )
        # Chép lời streaming thật Gemini Live (khi chọn nguồn đó):
        # chữ tạm hiện dần, câu chốt vào transcript như thường; lỗi
        # hẳn thì _gemini_fallback bật và câu nói quay về đường chép
        # từng câu dự phòng (Groq/Cloudflare/offline).
        self._gemini_streamer = None
        self._gemini_fallback = False
        self._gemini_started_elapsed = 0.0
        self.transcriber = StreamingTranscriber(
            models=self.models,
            on_segment=lambda seg: self.events.put(("segment", seg)),
            on_status=lambda text: self.events.put(("status", text)),
            on_error=lambda text: self.events.put(("error", text)),
            speaker_provider=lambda: self.current_speaker,
            on_shared_busy=lambda: self.events.put(("shared_busy", None)),
        )
        self.player = Player()
        self.meeting = Meeting(
            template=self.settings.template,
            chair=self.settings.default_chair,
            secretary=self.settings.default_secretary,
        )
        self.current_speaker = "Chưa xác định"
        self.diarizer = OnlineDiarizer(palette=list(SPEAKER_COLORS))
        # Tên bấm trên thẻ: thắng cho câu kế tiếp rồi tự nhả, để nhận
        # diện tự động tiếp tục; cụm giọng học tên này.
        self._manual_speaker_override = ""
        self._wave_color = SPEAKER_COLORS[0]
        self.levels: deque = deque(
            [(0.0, self._wave_color)] * 72, maxlen=72)
        self.current_level = 0.0
        self.current_peak = 0.0
        self.stopping = False
        self.busy_file = False
        self._final_pass_meeting_id = ""
        self._file_cancel = threading.Event()
        self._final_dialog = None
        self._final_dialog_label = None
        self.ai_cancel = threading.Event()
        self.ai_running = False
        # Tự viết lại biên bản bằng AI trong lúc họp (debounce + backoff,
        # khóa khi người dùng sửa tay để không ghi đè).
        self._auto_ai = AutoRewriteState()
        self._auto_ai_text = ""
        self._auto_ai_meeting_id = ""
        self._last_minutes_rendered = ""
        self.ai_progress_dialog = None
        self.ai_progress_bar = None
        self.ai_progress_label = None
        self._shared_busy_dialog = None
        self.groq_status_label = None
        self._search_after = None
        self._segment_rows: dict[str, ctk.CTkFrame] = {}
        self._speaker_buttons: dict[str, ctk.CTkButton] = {}

        self._build_layout()
        self.root.bind("<Configure>", self._on_root_configure)
        self._load_initial_meeting()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._bind_shortcuts()
        self.root.after(120, self._poll)
        if self.settings.auto_check_update:
            self.root.after(1800, lambda: self.check_updates(manual=False))

    def _apply_column_min_widths(self) -> None:
        """Co bề ngang tối thiểu của 3 cột theo tỷ lệ giao diện."""
        if self._main_frame is None:
            return
        for column, min_width in enumerate(
                column_min_widths(self.ui_scale)):
            self._main_frame.grid_columnconfigure(
                column, minsize=min_width)

    def _on_root_configure(self, event) -> None:
        """Ghi nhận cửa sổ đổi kích thước, chỉnh tỷ lệ sau khi dừng kéo.

        Chỉ xử lý sự kiện của cửa sổ gốc. Việc chỉnh tỷ lệ được trì
        hoãn ngắn để kéo cửa sổ/phóng to tối đa không làm giao diện
        co giãn liên tục theo từng pixel.
        """
        if event.widget is not self.root:
            return
        if event.width <= 1 or event.height <= 1:
            return
        self._pending_window_size = (event.width, event.height)
        if self._resize_after is not None:
            self.root.after_cancel(self._resize_after)
        self._resize_after = self.root.after(
            160, self._apply_responsive_scale)

    def _apply_responsive_scale(self) -> None:
        """Đặt lại tỷ lệ giao diện theo kích thước cửa sổ hiện tại."""
        self._resize_after = None
        width, height = self._pending_window_size
        scale = compute_ui_scale(width, height)
        if scale == self.ui_scale:
            return
        self.ui_scale = scale
        ctk.set_widget_scaling(scale)
        self._apply_column_min_widths()

    def _set_window_icon(self) -> None:
        """Gắn icon VIP Pro cho cửa sổ và thanh tác vụ."""
        try:
            ico_path = png_path = None
            candidates = []
            bundle_dir = getattr(sys, "_MEIPASS", None)
            if bundle_dir:
                candidates.append(os.path.join(bundle_dir, "assets"))
            candidates.append(os.path.join(os.getcwd(), "assets"))
            candidates.append(APP_HOME)
            for directory in candidates:
                ico = os.path.join(directory, "icon.ico")
                png = os.path.join(directory, "icon.png")
                if os.path.exists(ico) or os.path.exists(png):
                    ico_path = ico if os.path.exists(ico) else None
                    png_path = png if os.path.exists(png) else None
                    break
            if ico_path is None and png_path is None:
                from .icon_art import save_icon_files

                ico_path, png_path = save_icon_files(APP_HOME)
            if os.name == "nt" and ico_path:
                self.root.iconbitmap(ico_path)
            if png_path:
                self._icon_photo = tk.PhotoImage(file=png_path)
                self.root.iconphoto(True, self._icon_photo)
        except Exception:
            pass  # icon chỉ là trang trí, không để lỗi chặn khởi động

    # ------------------------------------------------------------------
    # Bố cục
    # ------------------------------------------------------------------
    def _build_layout(self) -> None:
        self.root.configure(fg_color=BG)
        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_columnconfigure(0, weight=1)
        self._build_header()

        main = ctk.CTkFrame(self.root, fg_color="transparent")
        self._main_frame = main
        main.grid(row=1, column=0, sticky="nsew", padx=14, pady=(4, 8))
        main.grid_rowconfigure(0, weight=1)
        main.grid_columnconfigure(1, weight=3)
        main.grid_columnconfigure(2, weight=2)
        self._apply_column_min_widths()

        self._build_left(main)
        self._build_center(main)
        self._build_right(main)
        self._build_status_bar()

    def _build_header(self) -> None:
        # Header lưới 2 dòng cân hai bên:
        #   dòng 1: tiêu đề app          | các nút Cập nhật/Cài đặt/Tối
        #   dòng 2: bản quyền · tác giả  | huy hiệu trạng thái online
        # Hai dòng cùng chiều cao cố định (34/24, tự co theo tỉ lệ màn
        # hình) để trái-phải thẳng hàng, không bên nào cao thấp lệch nhau.
        header = ctk.CTkFrame(self.root, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 6))
        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=0)
        ctk.CTkLabel(
            header, text=f"🎙  {APP_NAME}", height=34,
            font=_font(19, bold=True), text_color=TEXT, anchor="w",
        ).grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            header, height=24,
            text=f"{COPYRIGHT_LINE}  ·  {AUTHOR_LINE}",
            font=_font(11), text_color=MUTED, anchor="w",
        ).grid(row=1, column=0, sticky="ew", pady=(4, 0))
        header_actions = ctk.CTkFrame(header, fg_color="transparent")
        header_actions.grid(row=0, column=1, sticky="e", padx=(16, 0))
        self.update_button = ctk.CTkButton(
            header_actions, text=f"Cập nhật · v{APP_VERSION}",
            width=150, height=34,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=lambda: self.check_updates(manual=True),
        )
        self.update_button.pack(side="left")
        ctk.CTkButton(
            header_actions, text="⚙ Cài đặt", width=92, height=34,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.open_settings,
        ).pack(side="left", padx=(8, 0))
        self.theme_button = ctk.CTkButton(
            header_actions,
            text="🌙 Tối" if self.settings.theme != "dark" else "☀ Sáng",
            width=76, height=34, fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=self._toggle_theme,
        )
        self.theme_button.pack(side="left", padx=(8, 0))
        self.mode_badge = ctk.CTkLabel(
            header, text="  ● XỬ LÝ CỤC BỘ  ", height=24,
            font=_font(10, bold=True), text_color=GREEN,
            fg_color=ACCENT_SOFT, corner_radius=10, anchor="e",
        )
        self.mode_badge.grid(row=1, column=1, sticky="ew",
                             padx=(16, 0), pady=(4, 0))
        self._refresh_mode_badge()

    def _build_left(self, main) -> None:
        left = ctk.CTkFrame(main, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left.grid_rowconfigure(3, weight=1)
        left.grid_columnconfigure(0, weight=1)

        actions = ctk.CTkFrame(left, fg_color="transparent")
        actions.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))
        ctk.CTkButton(
            actions, text="＋ Cuộc họp mới", font=_font(13, bold=True),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
            command=self.new_meeting,
        ).pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkButton(
            actions, text="Nhập file ghi âm", fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=self.import_audio,
        ).pack(side="left", expand=True, fill="x")

        self.search_entry = ctk.CTkEntry(left, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT,
             placeholder_text="🔎 Tìm cuộc họp, nội dung, người nói..."
        )
        self.search_entry.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))
        self.search_entry.bind("<KeyRelease>", self._on_search_typed)

        ctk.CTkLabel(left, text="THƯ VIỆN CUỘC HỌP", font=_font(11, bold=True),
                     text_color=MUTED).grid(
            row=2, column=0, sticky="w", padx=14)
        self.library_frame = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.library_frame.grid(row=3, column=0, sticky="nsew", padx=8, pady=(4, 8))
        self.library_frame.grid_columnconfigure(0, weight=1)

        info = ctk.CTkFrame(left, fg_color="transparent")
        info.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 12))
        info.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(info, text="THÔNG TIN BIÊN BẢN", font=_font(11, bold=True),
                     text_color=MUTED).grid(
            row=0, column=0, sticky="w", pady=(0, 6))

        def field_label(row, text):
            ctk.CTkLabel(info, text=text, font=_font(11, bold=True),
                         text_color=MUTED).grid(
                row=row, column=0, sticky="w", pady=(4, 2))

        field_label(1, "Tên cuộc họp")
        self.title_entry = self._form_entry(
            info, 2, "Ví dụ: Họp giao ban tháng 12/2026")
        field_label(3, "Mẫu biên bản")
        template_labels = [TEMPLATES[k]["label"] for k in TEMPLATES]
        self.template_menu = ctk.CTkOptionMenu(info, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=template_labels, command=self._on_template_changed)
        self.template_menu.grid(row=4, column=0, sticky="ew", pady=(0, 6))
        field_label(5, "Địa điểm họp")
        self.location_entry = self._form_entry(
            info, 6, "Ví dụ: Phòng họp Chi cục")
        field_label(7, "Chủ trì cuộc họp")
        self.chair_entry = self._form_entry(
            info, 8, "Họ tên, chức vụ người chủ trì")
        field_label(9, "Thư ký cuộc họp")
        self.secretary_entry = self._form_entry(
            info, 10, "Họ tên người ghi biên bản")

        ctk.CTkLabel(info, text="Thành phần tham dự (thêm từng người/đơn vị)",
                     font=_font(12, bold=True)).grid(
            row=11, column=0, sticky="w", pady=(6, 4))
        add_row = ctk.CTkFrame(info, fg_color="transparent")
        add_row.grid(row=12, column=0, sticky="ew")
        add_row.grid_columnconfigure(0, weight=1)
        self.participant_entry = ctk.CTkEntry(add_row, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT,
             placeholder_text="Ví dụ: Nguyễn Văn A - Phòng QLCN")
        self.participant_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.participant_entry.bind("<Return>", lambda _e: self.add_participant())
        ctk.CTkButton(add_row, text="Thêm", width=58,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
                      command=self.add_participant).grid(row=0, column=1)
        self.participants_frame = ctk.CTkFrame(info, fg_color="transparent")
        self.participants_frame.grid(row=13, column=0, sticky="ew", pady=(6, 0))

        ctk.CTkLabel(info, text="Chương trình / nội dung họp (thêm từng mục)",
                     font=_font(12, bold=True)).grid(
            row=14, column=0, sticky="w", pady=(8, 4))
        agenda_row = ctk.CTkFrame(info, fg_color="transparent")
        agenda_row.grid(row=15, column=0, sticky="ew")
        agenda_row.grid_columnconfigure(0, weight=1)
        self.agenda_entry = ctk.CTkEntry(agenda_row, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT,
             placeholder_text="Ví dụ: Báo cáo tổng đàn quý IV")
        self.agenda_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.agenda_entry.bind("<Return>", lambda _e: self.add_agenda())
        ctk.CTkButton(agenda_row, text="Thêm", width=58,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
                      command=self.add_agenda).grid(row=0, column=1)
        self.agenda_frame = ctk.CTkFrame(info, fg_color="transparent")
        self.agenda_frame.grid(row=16, column=0, sticky="ew", pady=(6, 0))

    def _badge_usage_counts(self) -> dict:
        """Lượt dùng cho huy hiệu, cộng phút Gemini đang streaming."""
        counts = online_ai.usage_counts()
        if getattr(self, "_gemini_streamer", None) is not None:
            live = max(0.0, self.recorder.elapsed
                       - getattr(self, "_gemini_started_elapsed", 0.0))
            counts["gemini_live_seconds"] = (
                counts.get("gemini_live_seconds", 0) + live)
        return counts

    def _render_mode_badge(self, state: str, phase: bool = True) -> None:
        """Vẽ huy hiệu: luôn có trạng thái + mô hình + lượt dùng."""
        color = (RECORD_RED if state == "error"
                 else GREEN if phase or state not in ("checking", "sending")
                 else MUTED)
        self.mode_badge.configure(
            text=online_ai.badge_text(
                self.settings, state,
                usage=self._badge_usage_counts(), phase=phase),
            text_color=color)

    def _set_online_light(self, state: str) -> None:
        """Đèn trạng thái online ở huy hiệu góc trên phải."""
        self._online_light = state
        if state in ("checking", "sending"):
            self._blink_online_light()
        else:
            self._render_mode_badge(state)

    def _blink_online_light(self, phase: bool = True) -> None:
        """Đèn chớp khi đang gửi/kiểm tra; chữ vẫn đủ mô hình + lượt."""
        if getattr(self, "_online_light", "") not in ("checking", "sending"):
            return
        self._render_mode_badge(self._online_light, phase=phase)
        self.root.after(450, lambda: self._blink_online_light(not phase))

    def _refresh_mode_badge(self) -> None:
        """Huy hiệu góc trên: nguồn/mô hình đang dùng + lượt miễn phí."""
        self._online_light = "idle"
        self._render_mode_badge("idle")
        if not getattr(self, "_badge_tick_started", False):
            self._badge_tick_started = True
            self.root.after(5000, self._badge_tick)

    def _badge_tick(self) -> None:
        """Cập nhật lượt dùng trực tiếp mỗi 5 giây (kể cả streaming)."""
        try:
            state = getattr(self, "_online_light", "idle")
            if state not in ("checking", "sending"):
                self._render_mode_badge(state)
            self.root.after(5000, self._badge_tick)
        except Exception:
            pass  # cửa sổ đã đóng

    def _form_entry(self, parent, row, placeholder):
        entry = ctk.CTkEntry(parent, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT, placeholder_text=placeholder)
        entry.grid(row=row, column=0, sticky="ew", pady=(0, 6))
        entry.bind("<FocusOut>", lambda _e: self.sync_form())
        entry.bind("<Return>", lambda _e: self.sync_form())
        return entry

    def _build_center(self, main) -> None:
        center = ctk.CTkFrame(main, fg_color="transparent")
        center.grid(row=0, column=1, sticky="nsew", padx=(0, 10))
        center.grid_rowconfigure(2, weight=1)
        center.grid_columnconfigure(0, weight=1)

        record_card = ctk.CTkFrame(center, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        record_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        record_card.grid_columnconfigure(1, weight=1)

        self.record_button = ctk.CTkButton(
            record_card, text="●\nBắt đầu\nghi âm", width=118, height=104,
            corner_radius=52, fg_color=RECORD_RED, hover_color=RECORD_HOVER,
            border_width=7, border_color=RECORD_RING, text_color="white",
            font=_font(14, bold=True), command=self.toggle_recording,
        )
        self.record_button.grid(row=0, column=0, rowspan=2, padx=16, pady=14)

        top_row = ctk.CTkFrame(record_card, fg_color="transparent")
        top_row.grid(row=0, column=1, sticky="ew", padx=(0, 14), pady=(12, 0))
        self.record_status = ctk.CTkLabel(
            top_row, text="Sẵn sàng ghi âm", font=_font(14, bold=True),
            text_color=ACCENT)
        self.record_status.pack(side="left")
        self.timer_label = ctk.CTkLabel(
            top_row, text="00:00", font=_font(26, bold=True))
        self.timer_label.pack(side="right")

        self.waveform = tk.Canvas(
            record_card, height=74, highlightthickness=0, bd=0,
            bg="#E7E1FF" if self.settings.theme != "dark" else "#1C2440")
        self.waveform.grid(row=1, column=1, sticky="ew", padx=(0, 14))
        self.waveform.bind("<Configure>", lambda _e: self._draw_waveform())

        controls = ctk.CTkFrame(record_card, fg_color="transparent")
        controls.grid(row=2, column=0, columnspan=2, sticky="ew",
                      padx=14, pady=(10, 6))
        self.pause_button = ctk.CTkButton(
            controls, text="⏸ Tạm dừng", width=108, state="disabled",
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.toggle_pause)
        self.pause_button.pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            controls, text="★ Đánh dấu mốc (Ctrl+M)", width=172,
            fg_color="#E8890C", hover_color="#C96F06",
            command=self.add_bookmark,
        ).pack(side="left", padx=(0, 12))

        ctk.CTkLabel(controls, text="Mô hình", font=_font(11)).pack(side="left")
        self.model_menu = ctk.CTkOptionMenu(controls, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=MODELS, width=118, command=self._on_model_changed)
        self.model_menu.pack(side="left", padx=(4, 8))
        self.model_menu.set(self.settings.model)
        self.device_menu = ctk.CTkOptionMenu(controls, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=list(DEVICE_LABELS.values()), width=104,
            command=self._on_device_changed)
        self.device_menu.pack(side="left", padx=(0, 8))
        self.device_menu.set(DEVICE_LABELS[self.settings.device])
        self.quality_menu = ctk.CTkOptionMenu(controls, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=list(QUALITY_LABELS.values()), width=104,
            command=self._on_quality_changed)
        self.quality_menu.pack(side="left", padx=(0, 8))
        self.quality_menu.set(QUALITY_LABELS[self.settings.quality])

        mic_row = ctk.CTkFrame(record_card, fg_color="transparent")
        mic_row.grid(row=3, column=0, columnspan=2, sticky="ew",
                     padx=14, pady=(0, 12))
        ctk.CTkLabel(mic_row, text="🎤 Micro", font=_font(11)).pack(side="left")
        self.microphones = list_input_devices()
        mic_names = ["Micro mặc định"] + [d["name"] for d in self.microphones]
        self.mic_menu = ctk.CTkOptionMenu(mic_row, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=mic_names, width=320, command=self._on_mic_changed)
        self.mic_menu.pack(side="left", padx=(6, 10))
        if self.settings.microphone in mic_names:
            self.mic_menu.set(self.settings.microphone)
        self.level_warning = ctk.CTkLabel(
            mic_row, text="", font=_font(11, bold=True), text_color=AMBER)
        self.level_warning.pack(side="left")

        speaker_card = ctk.CTkFrame(center, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        speaker_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        ctk.CTkLabel(
            speaker_card,
            text="NGƯỜI ĐANG NÓI  (bấm tên hoặc phím 1-9 khi đổi người phát biểu)",
            font=_font(11, bold=True), text_color=MUTED,
        ).pack(anchor="w", padx=14, pady=(10, 6))
        self.speaker_frame = ctk.CTkFrame(speaker_card, fg_color="transparent")
        self.speaker_frame.pack(fill="x", padx=12, pady=(0, 12))

        transcript_card = ctk.CTkFrame(center, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        transcript_card.grid(row=2, column=0, sticky="nsew")
        transcript_card.grid_rowconfigure(1, weight=1)
        transcript_card.grid_columnconfigure(0, weight=1)
        head = ctk.CTkFrame(transcript_card, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        ctk.CTkLabel(head, text="Bản chép lời trực tiếp",
                     font=_font(15, bold=True)).pack(side="left")
        self.live_status = ctk.CTkLabel(
            head, text="", font=_font(11), text_color=MUTED)
        self.live_status.pack(side="left", padx=(10, 0))
        ctk.CTkButton(
            head, text="▶ Phát lại", width=86,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=lambda: self.play_from(0),
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            head, text="■ Dừng phát", width=92,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.player.stop,
        ).pack(side="right")
        self.transcript_frame = ctk.CTkScrollableFrame(
            transcript_card, fg_color="transparent")
        self.transcript_frame.grid(row=1, column=0, sticky="nsew",
                                   padx=10, pady=(0, 8))
        self.transcript_frame.grid_columnconfigure(0, weight=1)

        # Dòng chữ tạm của streaming thật (Gemini Live): hiện dần
        # ngay khi đang nói, chốt câu xong thì ẩn đi.
        self.partial_label = ctk.CTkLabel(
            transcript_card, text="", font=_font(12),
            text_color=MUTED, wraplength=640, justify="left",
            anchor="w")
        self.partial_label.grid(row=2, column=0, sticky="ew",
                                padx=14, pady=(0, 6))
        self.partial_label.grid_remove()

        note_row = ctk.CTkFrame(transcript_card, fg_color="transparent")
        note_row.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 8))
        note_row.grid_columnconfigure(0, weight=1)
        self.note_entry = ctk.CTkEntry(note_row, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT,
             placeholder_text="Ghi chú nhanh trong lúc họp, Enter để chèn vào biên bản...")
        self.note_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.note_entry.bind("<Return>", lambda _e: self.add_note())
        ctk.CTkButton(note_row, text="Chèn ghi chú", width=104,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
                      command=self.add_note).grid(row=0, column=1)

        export_row = ctk.CTkFrame(transcript_card, fg_color="transparent")
        export_row.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 12))
        ctk.CTkButton(
            export_row, text="📄 Xuất Word", font=_font(12, bold=True),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
            command=lambda: self.export("docx"),
        ).pack(side="left", padx=(0, 6))
        for label, kind in [("TXT", "txt"), ("Markdown", "md"),
                            ("Phụ đề SRT", "srt"), ("JSON", "json"),
                            ("CSV việc cần làm", "csv")]:
            ctk.CTkButton(
                export_row, text=label, width=104 if len(label) > 5 else 58,
                fg_color=BTN_SOFT, hover_color=BTN_HOVER,
                text_color=TEXT,
                command=lambda k=kind: self.export(k),
            ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            export_row, text="Chuyển lại toàn bộ (chính xác nhất)", width=224,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.retranscribe_all,
        ).pack(side="right")

    def _build_right(self, main) -> None:
        right = ctk.CTkFrame(main, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        right.grid(row=0, column=2, sticky="nsew")
        right.grid_rowconfigure(0, weight=1)
        right.grid_columnconfigure(0, weight=1)
        self.tabs = ctk.CTkTabview(
            right, fg_color=CARD_ALT, segmented_button_fg_color=BTN_SOFT,
            segmented_button_selected_color=ACCENT,
            segmented_button_selected_hover_color=ACCENT_HOVER,
            segmented_button_unselected_color=BTN_SOFT,
            segmented_button_unselected_hover_color=BTN_HOVER,
            text_color=TEXT)
        self.tabs.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        minutes_tab = self.tabs.add("Biên bản trực tiếp")
        minutes_tab.grid_rowconfigure(1, weight=1)
        minutes_tab.grid_columnconfigure(0, weight=1)
        # Hàng 1 của panel phải là thanh tab (Biên bản trực tiếp / Quyết
        # định & Việc cần làm / Tóm tắt & Thống kê) do CTkTabview vẽ;
        # hàng 2 là cụm điều khiển, tách thành 2 dòng cho thoáng:
        # dòng trên công tắc tự viết lại, dòng dưới hai nút bấm.
        tools = ctk.CTkFrame(minutes_tab, fg_color="transparent")
        tools.grid(row=0, column=0, sticky="ew", pady=(4, 8))
        tools.grid_columnconfigure(0, weight=1)
        tools.grid_columnconfigure(1, weight=1)
        self.auto_minutes_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            tools, text="Tự viết lại bằng AI khi đang họp",
            variable=self.auto_minutes_var, font=_font(11),
            progress_color=ACCENT, text_color=TEXT,
            command=self._on_auto_minutes_toggled,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.ai_button = ctk.CTkButton(
            tools, text="✨ Viết lại bằng AI",
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
            command=self.rewrite_with_ai,
        )
        self.ai_button.grid(row=1, column=0, sticky="ew", padx=(0, 3))
        ctk.CTkButton(
            tools, text="Lưu bản đã sửa",
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.save_minutes_override,
        ).grid(row=1, column=1, sticky="ew", padx=(3, 0))
        self.auto_ai_status = ctk.CTkLabel(
            tools, text="", font=_font(10), text_color=MUTED, anchor="w")
        self.auto_ai_status.grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.minutes_text = ctk.CTkTextbox(
            minutes_tab, wrap="word", font=_font(12), fg_color=CARD_ALT, text_color=TEXT, border_width=1, border_color=BORDER)
        self.minutes_text.grid(row=1, column=0, sticky="nsew")

        actions_tab = self.tabs.add("Quyết định & Việc cần làm")
        actions_tab.grid_rowconfigure(0, weight=1)
        actions_tab.grid_columnconfigure(0, weight=1)
        self.actions_frame = ctk.CTkScrollableFrame(
            actions_tab, fg_color="transparent")
        self.actions_frame.grid(row=0, column=0, sticky="nsew")
        self.actions_frame.grid_columnconfigure(0, weight=1)

        stats_tab = self.tabs.add("Tóm tắt & Thống kê")
        stats_tab.grid_rowconfigure(0, weight=1)
        stats_tab.grid_columnconfigure(0, weight=1)
        self.stats_frame = ctk.CTkScrollableFrame(
            stats_tab, fg_color="transparent")
        self.stats_frame.grid(row=0, column=0, sticky="nsew")
        self.stats_frame.grid_columnconfigure(0, weight=1)

    def _build_status_bar(self) -> None:
        bar = ctk.CTkFrame(self.root, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 10))
        self.status_label = ctk.CTkLabel(
            bar, text="Sẵn sàng", font=_font(11),
            text_color=MUTED)
        self.status_label.pack(side="left")
        ctk.CTkLabel(
            bar,
            text="Phím tắt: Ctrl+R ghi/dừng · Ctrl+P tạm dừng · Ctrl+M đánh dấu · "
                 "Ctrl+S lưu · 1-9 đổi người nói",
            font=_font(11), text_color=MUTED,
        ).pack(side="right")

    # ------------------------------------------------------------------
    # Trạng thái / thông báo
    # ------------------------------------------------------------------
    def set_status(self, text: str) -> None:
        self.status_label.configure(text=text)

    def _toggle_theme(self) -> None:
        self.settings.theme = "light" if self.settings.theme == "dark" else "dark"
        ctk.set_appearance_mode(self.settings.theme)
        self.theme_button.configure(
            text="☀ Sáng" if self.settings.theme == "dark" else "🌙 Tối")
        self.waveform.configure(
            bg="#1C2440" if self.settings.theme == "dark" else "#E7E1FF")
        save_settings(self.settings)

    # ------------------------------------------------------------------
    # Thư viện và thông tin cuộc họp
    # ------------------------------------------------------------------
    def _load_initial_meeting(self) -> None:
        interrupted = self.store.mark_interrupted()
        # Mỗi lần mở app bắt đầu bằng cuộc họp mới trống; các cuộc họp cũ
        # nằm trong thư viện bên trái, nhấn vào để mở lại khi cần. Chỉ khi
        # có cuộc họp ghi dở (mất điện/đóng app giữa chừng) mới mở lại
        # chính cuộc họp đó để tiếp tục.
        if interrupted:
            loaded = self.store.load_meeting(interrupted[0]["id"])
            if loaded:
                self.meeting = loaded
        else:
            self.store.save_meeting(self.meeting)
        self._show_meeting()
        self.refresh_library()
        if interrupted:
            names = ", ".join(item["title"] for item in interrupted)
            self.set_status(
                f"Đã khôi phục cuộc họp ghi dở từ phiên trước: {names}")
            messagebox.showinfo(
                "Khôi phục cuộc họp",
                "Phát hiện cuộc họp ghi dở từ phiên trước (có thể do mất điện "
                f"hoặc đóng app): {names}.\n\nBản ghi âm và nội dung đã chuyển "
                "vẫn còn nguyên trong thư viện.")

    def refresh_library(self) -> None:
        for child in self.library_frame.winfo_children():
            child.destroy()
        query = self.search_entry.get().strip()
        meetings = self.store.list_meetings(query)
        if not meetings:
            ctk.CTkLabel(
                self.library_frame, text="Chưa có cuộc họp nào.",
                font=_font(11), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=6, pady=6)
            return
        status_labels = {
            "draft": "Bản nháp", "recording": "Đang ghi",
            "interrupted": "Ghi dở - đã khôi phục", "done": "Hoàn tất",
        }
        for row, item in enumerate(meetings):
            frame = ctk.CTkFrame(self.library_frame, fg_color="transparent")
            frame.grid(row=row, column=0, sticky="ew", pady=2)
            frame.grid_columnconfigure(0, weight=1)
            when = datetime.fromtimestamp(item["created_at"]).strftime(
                "%d/%m/%Y %H:%M")
            duration = format_clock(item["duration_sec"]) if item["duration_sec"] else "--:--"
            active = item["id"] == self.meeting.id
            button = ctk.CTkButton(
                frame,
                text=f"{'▶ ' if active else ''}{item['title']}\n"
                     f"{when} · {duration} · {status_labels.get(item['status'], item['status'])}",
                anchor="w", height=46, font=_font(11, bold=active),
                fg_color=ACCENT if active else BTN_SOFT, hover_color=ACCENT_HOVER if active else BTN_HOVER,
                text_color="white" if active else TEXT,
                command=lambda mid=item["id"]: self.open_meeting(mid),
            )
            button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
            ctk.CTkButton(
                frame, text="✕", width=30, height=46,
                fg_color="transparent", text_color=RECORD_RED,
                hover_color=BTN_HOVER,
                command=lambda mid=item["id"], title=item["title"]:
                    self.delete_meeting(mid, title),
            ).grid(row=0, column=1)

    def _on_search_typed(self, _event=None) -> None:
        if self._search_after:
            self.root.after_cancel(self._search_after)
        self._search_after = self.root.after(350, self.refresh_library)

    def open_meeting(self, meeting_id: str) -> None:
        if self.recorder.recording:
            messagebox.showwarning(
                "Đang ghi âm", "Hãy dừng ghi âm trước khi mở cuộc họp khác.")
            return
        self.sync_form()
        loaded = self.store.load_meeting(meeting_id)
        if loaded is None:
            return
        self.player.stop()
        self.meeting = loaded
        self.current_speaker = "Chưa xác định"
        self.diarizer.reset()
        self._manual_speaker_override = ""
        self._show_meeting()
        self.refresh_library()
        self.set_status(f"Đã mở cuộc họp: {loaded.title}")

    def delete_meeting(self, meeting_id: str, title: str) -> None:
        if self.recorder.recording and meeting_id == self.meeting.id:
            messagebox.showwarning(
                "Đang ghi âm", "Không thể xóa cuộc họp đang ghi âm.")
            return
        if not messagebox.askyesno(
                "Xóa cuộc họp",
                f"Xóa cuộc họp “{title}” khỏi thư viện?\n"
                "Biên bản và bản chép lời sẽ bị xóa vĩnh viễn."):
            return
        delete_audio = messagebox.askyesno(
            "Xóa file ghi âm",
            "Xóa luôn file ghi âm của cuộc họp này khỏi máy?")
        self.store.delete_meeting(meeting_id, delete_audio=delete_audio)
        if meeting_id == self.meeting.id:
            self.meeting = Meeting(
                template=self.settings.template,
                chair=self.settings.default_chair,
                secretary=self.settings.default_secretary,
            )
            self.store.save_meeting(self.meeting)
            self._show_meeting()
        self.refresh_library()
        self.set_status(f"Đã xóa cuộc họp: {title}")

    def new_meeting(self, copy_from_current: bool = False) -> None:
        if self.recorder.recording:
            messagebox.showwarning(
                "Đang ghi âm", "Hãy dừng ghi âm trước khi tạo cuộc họp mới.")
            return
        self.sync_form()
        previous = self.meeting
        self.meeting = Meeting(
            template=previous.template if copy_from_current else self.settings.template,
            title=previous.title if copy_from_current else "Cuộc họp mới",
            location=previous.location if copy_from_current else "",
            chair=previous.chair if copy_from_current else self.settings.default_chair,
            secretary=(previous.secretary if copy_from_current
                       else self.settings.default_secretary),
            participants=list(previous.participants) if copy_from_current else [],
            agenda=list(previous.agenda) if copy_from_current else [],
        )
        self.current_speaker = "Chưa xác định"
        self.diarizer.reset()
        self._manual_speaker_override = ""
        self.store.save_meeting(self.meeting)
        self._show_meeting()
        self.refresh_library()
        self.title_entry.focus_set()
        self.title_entry.select_range(0, "end")
        self.set_status("Đã tạo cuộc họp mới")

    def _show_meeting(self) -> None:
        # Cuộc họp khác: bỏ bản AI/khóa sửa tay của cuộc họp trước.
        self._auto_ai.reset()
        self._auto_ai_text = ""
        self._auto_ai_meeting_id = ""
        self._last_minutes_rendered = ""
        self._set_auto_ai_status("")
        meeting = self.meeting
        for entry, value in [
            (self.title_entry, meeting.title),
            (self.location_entry, meeting.location),
            (self.chair_entry, meeting.chair),
            (self.secretary_entry, meeting.secretary),
        ]:
            entry.delete(0, "end")
            if value:
                entry.insert(0, value)
        template = TEMPLATES.get(meeting.template, TEMPLATES["giao_ban"])
        self.template_menu.set(template["label"])
        self.timer_label.configure(text=format_clock(meeting.duration_sec))
        self.record_status.configure(
            text="Sẵn sàng ghi âm" if not meeting.segments else "Đã có nội dung họp",
            text_color=ACCENT)
        self._rebuild_participants()
        self._rebuild_agenda()
        self._rebuild_speaker_chips()
        self._rebuild_transcript()
        self.refresh_minutes_panels(force=True)

    def sync_form(self) -> None:
        meeting = self.meeting
        meeting.title = self.title_entry.get().strip() or "Cuộc họp mới"
        meeting.location = self.location_entry.get().strip()
        meeting.chair = self.chair_entry.get().strip()
        meeting.secretary = self.secretary_entry.get().strip()
        self.store.save_meeting(meeting)
        self.refresh_minutes_panels()
        self.refresh_library()

    def _on_template_changed(self, label: str) -> None:
        for key, template in TEMPLATES.items():
            if template["label"] == label:
                self.meeting.template = key
                self.settings.template = key
                save_settings(self.settings)
                break
        self.store.save_meeting(self.meeting)
        self.refresh_minutes_panels(force=True)

    def add_participant(self) -> None:
        name = self.participant_entry.get().strip()
        if not name:
            return
        if name not in self.meeting.participants:
            self.meeting.participants.append(name)
            self.store.save_meeting(self.meeting)
        self.participant_entry.delete(0, "end")
        self._rebuild_participants()
        self._rebuild_speaker_chips()
        self.refresh_minutes_panels()

    def _remove_participant(self, name: str) -> None:
        self.meeting.participants = [
            p for p in self.meeting.participants if p != name]
        if self.current_speaker == name:
            self.current_speaker = "Chưa xác định"
        self.store.save_meeting(self.meeting)
        self._rebuild_participants()
        self._rebuild_speaker_chips()

    def _rebuild_participants(self) -> None:
        for child in self.participants_frame.winfo_children():
            child.destroy()
        for row, name in enumerate(self.meeting.participants):
            frame = ctk.CTkFrame(self.participants_frame, fg_color="transparent")
            frame.grid(row=row, column=0, sticky="ew", pady=1)
            frame.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(frame, text=f"• {name}", font=_font(11),
                         anchor="w").grid(row=0, column=0, sticky="ew")
            ctk.CTkButton(
                frame, text="✕", width=24, height=22, fg_color="transparent",
                text_color=RECORD_RED, hover_color=BTN_HOVER,
                command=lambda n=name: self._remove_participant(n),
            ).grid(row=0, column=1)

    def add_agenda(self) -> None:
        item = self.agenda_entry.get().strip()
        if not item:
            return
        self.meeting.agenda.append(item)
        self.agenda_entry.delete(0, "end")
        self.store.save_meeting(self.meeting)
        self._rebuild_agenda()
        self.refresh_minutes_panels()

    def _remove_agenda(self, index: int) -> None:
        if 0 <= index < len(self.meeting.agenda):
            self.meeting.agenda.pop(index)
            self.store.save_meeting(self.meeting)
            self._rebuild_agenda()
            self.refresh_minutes_panels()

    def _rebuild_agenda(self) -> None:
        for child in self.agenda_frame.winfo_children():
            child.destroy()
        for row, item in enumerate(self.meeting.agenda):
            frame = ctk.CTkFrame(self.agenda_frame, fg_color="transparent")
            frame.grid(row=row, column=0, sticky="ew", pady=1)
            frame.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(frame, text=f"{row + 1}. {item}", font=_font(11),
                         anchor="w", wraplength=250, justify="left").grid(
                row=0, column=0, sticky="ew")
            ctk.CTkButton(
                frame, text="✕", width=24, height=22, fg_color="transparent",
                text_color=RECORD_RED, hover_color=BTN_HOVER,
                command=lambda i=row: self._remove_agenda(i),
            ).grid(row=0, column=1)

    def _speaker_color(self, speaker: str) -> str:
        color = self.diarizer.color_for(speaker)
        if color:
            return color
        names = self.meeting.participants + ["Chưa xác định"]
        if speaker in names:
            return SPEAKER_COLORS[names.index(speaker) % len(SPEAKER_COLORS)]
        index = sum(speaker.encode("utf-8")) % len(SPEAKER_COLORS)
        return SPEAKER_COLORS[index]

    def _rebuild_speaker_chips(self) -> None:
        for child in self.speaker_frame.winfo_children():
            child.destroy()
        self._speaker_buttons = {}
        detected = [c.label for c in self.diarizer.speakers
                    if c.label not in self.meeting.participants]
        names = self.meeting.participants + detected + ["Chưa xác định"]
        for index, name in enumerate(names):
            active = name == self.current_speaker
            button = ctk.CTkButton(
                self.speaker_frame,
                text=f"{index + 1}. {name}" if index < 9 else name,
                height=32, font=_font(12, bold=active),
                fg_color=self._speaker_color(name) if active else BTN_SOFT,
                text_color="white" if active else TEXT,
                command=lambda n=name: self.set_speaker(n),
            )
            button.grid(row=index // 4, column=index % 4, sticky="ew",
                        padx=3, pady=3)
            self.speaker_frame.grid_columnconfigure(index % 4, weight=1)
            self._speaker_buttons[name] = button

    def set_speaker(self, name: str) -> None:
        self.current_speaker = name
        # Bấm thẻ tên: tên này thắng cho câu kế tiếp và cụm giọng học
        # tên đó; sau câu đó nhận diện tự động tiếp tục. Bấm "Chưa xác
        # định" để hủy ghi đè, để app tự nhận diện hoàn toàn.
        self._manual_speaker_override = (
            "" if name == "Chưa xác định" else name)
        self._wave_color = self._speaker_color(name)
        self._rebuild_speaker_chips()
        if self.recorder.recording and not self.recorder.paused:
            self.record_status.configure(text=f"Đang ghi âm · {name}")

    # ------------------------------------------------------------------
    # Ghi âm và chuyển lời trực tiếp
    # ------------------------------------------------------------------
    def _on_model_changed(self, value: str) -> None:
        self.settings.model = value
        save_settings(self.settings)
        self.set_status(
            f"Đã chọn mô hình {value} (small cân bằng tốc độ/độ chính xác, "
            "medium và large-v3-turbo chính xác hơn nhưng chậm hơn)")

    def _on_device_changed(self, label: str) -> None:
        self.settings.device = next(
            k for k, v in DEVICE_LABELS.items() if v == label)
        save_settings(self.settings)

    def _on_quality_changed(self, label: str) -> None:
        self.settings.quality = next(
            k for k, v in QUALITY_LABELS.items() if v == label)
        save_settings(self.settings)

    def _on_mic_changed(self, name: str) -> None:
        self.settings.microphone = "" if name == "Micro mặc định" else name
        save_settings(self.settings)

    def _mic_index(self) -> int | None:
        for device in self.microphones:
            if device["name"] == self.settings.microphone:
                return device["index"]
        return None

    def toggle_recording(self) -> None:
        if self.recorder.recording:
            self.stop_recording()
        else:
            self.start_recording()

    def _online_config(self) -> dict:
        """Cấu hình online theo nguồn API đang chọn trong Cài đặt.

        Nguồn Gemini Live chép lời qua WebSocket riêng; cấu hình này
        là đường dự phòng từng câu (máy chủ chung Cloudflare điền
        sẵn) khi streaming chết giữa buổi, để không mất chữ.
        """
        if online_ai.online_source_of(self.settings) == "gemini_live":
            proxy_url = self.settings.proxy_url
            return {
                "enabled": self.settings.online_enabled,
                "api_key": self.settings.proxy_token,
                "mode": self.settings.stt_mode,
                "stt_model": self.settings.groq_stt_model,
                "base_url": proxy_url.rstrip("/") + "/v1",
                "proxy_url": proxy_url,
                "proxy_token": self.settings.proxy_token,
                "client_id": self.settings.client_id,
                "source_label": "Cloudflare Workers AI (dự phòng)",
            }
        key, base_url, using_proxy = online_ai.resolve_endpoint(
            self.settings)
        return {
            "enabled": self.settings.online_enabled,
            "api_key": key,
            "mode": self.settings.stt_mode,
            "stt_model": self.settings.groq_stt_model,
            "base_url": base_url,
            "proxy_url": self.settings.proxy_url if using_proxy else "",
            "proxy_token": self.settings.proxy_token if using_proxy else "",
            "client_id": self.settings.client_id,
            "source_label": online_ai.online_source_label(self.settings),
        }

    def start_recording(self) -> None:
        if self.busy_file:
            messagebox.showwarning(
                "Đang xử lý file", "Hãy chờ chuyển file ghi âm xong.")
            return
        self.sync_form()
        if self.meeting.segments or self.meeting.audio_path:
            answer = messagebox.askyesnocancel(
                "Cuộc họp đã có bản ghi",
                "Cuộc họp này đã có nội dung/bản ghi âm.\n\n"
                "Chọn Yes để tạo cuộc họp mới (giữ nguyên thành phần và "
                "chương trình) rồi ghi âm.\n"
                "Chọn No để ghi đè cuộc họp hiện tại (nội dung cũ bị xóa).\n"
                "Chọn Cancel để hủy.")
            if answer is None:
                return
            if answer:
                self.new_meeting(copy_from_current=True)
            else:
                self.meeting.segments = []
                self.meeting.summary_override = ""
                self.store.replace_segments(self.meeting)
                self._rebuild_transcript()
        self.player.stop()
        self.diarizer.reset()
        audio_path = os.path.join(
            self.store.audio_dir(), f"{self.meeting.id}.wav")
        self.transcriber.configure(
            self.settings.model, self.settings.device,
            self.settings.beam_size, self.settings.glossary,
            online_config=self._online_config())
        try:
            self.recorder.start(audio_path, self._mic_index())
        except Exception as exc:
            messagebox.showerror(
                "Không mở được micro",
                f"{exc}\n\nHãy kiểm tra micro và quyền truy cập micro của "
                "Windows (Cài đặt > Quyền riêng tư > Micro).")
            return
        self.transcriber.start()
        self._gemini_fallback = False
        self._sync_gemini_streamer()
        # Tự kiểm tra online ngay đầu buổi (luồng nền, tối đa 5 giây):
        # lỗi thì báo rõ nguyên nhân và chép dự phòng nhanh từ câu đầu,
        # thay vì họp nhiều phút không ra chữ mới biết online chết.
        # Nguồn Gemini Live tự báo lỗi qua streamer nên không cần.
        if self.settings.online_enabled and \
                online_ai.online_source_of(self.settings) != "gemini_live":
            threading.Thread(
                target=self._online_self_test_worker, daemon=True).start()
        self._auto_ai.reset(now=time.time())
        self._auto_ai_text = ""
        self._auto_ai_meeting_id = self.meeting.id
        self._set_auto_ai_status(
            "Biên bản sẽ tự viết lại bằng AI khi có đủ nội dung mới."
            if self.auto_minutes_var.get() else "")
        self.meeting.audio_path = audio_path
        self.meeting.started_at = time.time()
        self.meeting.ended_at = None
        self.meeting.duration_sec = 0.0
        self.meeting.status = "recording"
        self.store.save_meeting(self.meeting)
        self.stopping = False
        self.record_button.configure(text="■\nDừng &\nhoàn tất")
        self.pause_button.configure(state="normal", text="⏸ Tạm dừng")
        self.record_status.configure(
            text=f"Đang ghi âm · {self.current_speaker}", text_color=RECORD_RED)
        self.live_status.configure(
            text="Chữ và biên bản sẽ hiện dần trong lúc họp...")
        self.set_status("Đang ghi âm và chuyển lời trực tiếp")
        self.refresh_library()

    def _online_self_test_worker(self) -> None:
        ok, message = self.transcriber.run_online_self_test(timeout=5.0)
        if not ok and self.recorder.recording:
            self.events.put(("online_self_test_failed", message))

    def toggle_pause(self) -> None:
        if not self.recorder.recording:
            return
        if self.recorder.paused:
            self.recorder.resume()
            self.pause_button.configure(text="⏸ Tạm dừng")
            self.record_status.configure(
                text=f"Đang ghi âm · {self.current_speaker}",
                text_color=RECORD_RED)
        else:
            self.recorder.pause()
            self.pause_button.configure(text="▶ Tiếp tục ghi")
            self.record_status.configure(
                text="Đã tạm dừng ghi âm", text_color=AMBER)

    def stop_recording(self) -> None:
        if self._gemini_streamer is not None:
            self._gemini_streamer.stop()
            online_ai.record_gemini_live_seconds(
                max(0.0, self.recorder.elapsed
                    - self._gemini_started_elapsed))
            self._gemini_streamer = None
        self._set_partial_text("")
        duration = self.recorder.stop()
        self.transcriber.flush()
        self.meeting.duration_sec = duration
        self.meeting.ended_at = time.time()
        self.stopping = True
        self.record_button.configure(text="●\nBắt đầu\nghi âm")
        self.pause_button.configure(state="disabled", text="⏸ Tạm dừng")
        self.record_status.configure(
            text="Đang hoàn tất chuyển lời...", text_color=AMBER)
        self.store.save_meeting(self.meeting)
        self._maybe_finalize()

    def _maybe_finalize(self) -> None:
        if not self.stopping or self.transcriber.pending > 0:
            return
        self.stopping = False
        # Lượt chép lại cuối buổi ở độ chính xác cao nhất (beam 5) trên
        # toàn bộ WAV: bản realtime chỉ để xem trong lúc họp, bản cuối
        # mới quyết định chất lượng biên bản. Giữ nguyên bản realtime
        # cho tới khi lượt cuối xong hẳn; hủy/lỗi thì không mất chữ.
        path = self.meeting.audio_path
        if (self.settings.auto_final_transcribe and path
                and os.path.exists(path)
                and self.meeting.duration_sec >= 20
                and self._final_pass_meeting_id != self.meeting.id
                and not self.busy_file):
            self._final_pass_meeting_id = self.meeting.id
            if self.meeting.duration_sec > 45 * 60 and not messagebox.askyesno(
                    "Chép lại chính xác cuối buổi",
                    "Cuộc họp dài hơn 45 phút. Chép lại toàn bộ ở chế độ "
                    "chính xác nhất có thể mất khá lâu trên máy yếu.\n\n"
                    "Chạy lượt chép lại cuối buổi ngay bây giờ? "
                    "(Chọn No để giữ bản chép trực tiếp.)"):
                self._complete_meeting()
                return
            self.meeting.status = "done"
            self.store.save_meeting(self.meeting)
            self.record_status.configure(
                text="Đang chép lại chính xác cuối buổi...", text_color=AMBER)
            self._transcribe_file_async(
                self.meeting, path, replace=True, final_pass=True)
            return
        self._complete_meeting()

    def _complete_meeting(self) -> None:
        self.meeting.status = "done"
        self.store.save_meeting(self.meeting)
        self.record_status.configure(text="Đã hoàn tất cuộc họp", text_color=GREEN)
        self.live_status.configure(text="")
        self.set_status(
            f"Hoàn tất: {format_clock(self.meeting.duration_sec)} ghi âm, "
            f"{len(self.meeting.speech_segments)} câu phát biểu, "
            f"{self.meeting.word_count} từ. Biên bản sẵn sàng để xuất Word.")
        self.refresh_minutes_panels(force=True)
        self.refresh_library()

    def _on_utterance(self, utterance) -> None:
        if self.settings.auto_diarization:
            manual = utterance.speaker or ""
            try:
                assignment = self.diarizer.identify(
                    utterance.audio, manual_name=manual or None)
            except Exception:
                assignment = None
            if assignment is not None:
                utterance.speaker = assignment.label
                if manual and self._manual_speaker_override == manual:
                    self._manual_speaker_override = ""
                self.events.put(("speaker_detected", assignment))
        if self._gemini_streamer is not None and not self._gemini_fallback:
            # Streaming thật đang chép: câu VAD chỉ dùng để nhận diện
            # người nói/màu sóng âm, không gửi chép lần hai.
            return
        self.transcriber.submit(utterance)

    # ------------------------------------------------------------------
    # Chép lời streaming thật Gemini Live
    # ------------------------------------------------------------------
    def _on_audio_chunk(self, block) -> None:
        streamer = self._gemini_streamer
        if streamer is not None and not self._gemini_fallback:
            streamer.feed(block)

    def _sync_gemini_streamer(self) -> None:
        """Bật/tắt streamer theo nguồn đang chọn (ghi âm/cài đặt)."""
        want = (self.recorder.recording
                and self.settings.online_enabled
                and self.settings.stt_mode != "offline"
                and online_ai.online_source_of(self.settings)
                == "gemini_live")
        if want and self._gemini_streamer is None:
            if not self.settings.gemini_api_key.strip():
                self._gemini_fallback = True
                self.set_status(
                    "Chưa có khóa API Gemini cho streaming thật: app "
                    "chép bằng đường dự phòng. Vào Cài đặt dán khóa "
                    "Gemini miễn phí (aistudio.google.com/apikey).")
                return
            self._gemini_fallback = False
            self._gemini_started_elapsed = self.recorder.elapsed
            self._gemini_streamer = gemini_live.GeminiLiveStreamer(
                self.settings.gemini_api_key,
                on_partial=lambda text, start: self.events.put(
                    ("gemini_partial", (text, start))),
                on_final=lambda text, start, end: self.events.put(
                    ("gemini_final", (text, start, end))),
                on_status=lambda text: self.events.put(
                    ("gemini_status", text)),
                on_fallback=lambda reason: self.events.put(
                    ("gemini_fallback", reason)),
                clock=lambda: self.recorder.elapsed,
            )
            self._gemini_streamer.start()
            self._set_online_light("sending")
        elif not want and self._gemini_streamer is not None:
            self._gemini_streamer.stop()
            self._gemini_streamer = None
            self._set_partial_text("")

    def _set_partial_text(self, text: str) -> None:
        if text:
            self.partial_label.configure(
                text=f"🎧 Đang nghe: {text}")
            self.partial_label.grid()
        else:
            self.partial_label.configure(text="")
            self.partial_label.grid_remove()

    def add_bookmark(self) -> None:
        if not self.recorder.recording:
            self.set_status("Chỉ đánh dấu mốc được khi đang ghi âm.")
            return
        segment = Segment(
            start=self.recorder.elapsed, end=self.recorder.elapsed,
            speaker=self.current_speaker, text="Mốc quan trọng", kind="bookmark")
        self._insert_segment(segment)

    def add_note(self) -> None:
        text = self.note_entry.get().strip()
        if not text:
            return
        at = self.recorder.elapsed if self.recorder.recording else (
            self.meeting.duration_sec or 0.0)
        segment = Segment(
            start=at, end=at, speaker=self.current_speaker,
            text=text, kind="note")
        self.note_entry.delete(0, "end")
        self._insert_segment(segment)

    def _insert_segment(self, segment: Segment) -> None:
        self.meeting.segments.append(segment)
        self.meeting.segments.sort(key=lambda s: (s.start, s.created_at))
        self.store.save_segment(
            self.meeting.id, segment, int(segment.start * 100))
        # Nếu câu đến không đúng thứ tự thời gian thì dựng lại danh sách,
        # còn bình thường chỉ thêm một hàng cho nhẹ máy.
        if self.meeting.segments[-1] is segment:
            self._add_segment_row(segment)
            self._scroll_transcript_to_end()
        else:
            self._rebuild_transcript()
        self.refresh_minutes_panels()
        self.set_status(
            f"Đã tự lưu lúc {datetime.now().strftime('%H:%M:%S')} · "
            f"{len(self.meeting.speech_segments)} câu · "
            f"{self.meeting.word_count} từ")

    # ------------------------------------------------------------------
    # Transcript
    # ------------------------------------------------------------------
    def _rebuild_transcript(self) -> None:
        for child in self.transcript_frame.winfo_children():
            child.destroy()
        self._segment_rows = {}
        if not self.meeting.segments:
            ctk.CTkLabel(
                self.transcript_frame,
                text="Chưa có nội dung. Bấm “Bắt đầu ghi âm”, chọn người đang "
                     "nói rồi phát biểu - chữ sẽ hiện tại đây trong lúc họp, "
                     "biên bản bên phải tự cập nhật song song.",
                font=_font(12), text_color=MUTED,
                wraplength=520, justify="left",
            ).grid(row=0, column=0, sticky="w", padx=8, pady=10)
            return
        for segment in self.meeting.segments:
            self._add_segment_row(segment)

    def _add_segment_row(self, segment: Segment) -> None:
        # Xóa dòng hướng dẫn trống nếu còn.
        if not self._segment_rows:
            for child in self.transcript_frame.winfo_children():
                child.destroy()
        row = len(self._segment_rows)
        frame = ctk.CTkFrame(
            self.transcript_frame,
            fg_color=AMBER_BG if segment.kind == "bookmark"
            else ("#EFF6FF", "#17263B") if segment.kind == "note"
            else "transparent",
            corner_radius=8,
            border_width=2 if segment.kind == "speech" else 0,
            border_color=self._speaker_color(segment.speaker),
        )
        frame.grid(row=row, column=0, sticky="ew", padx=4, pady=2)
        frame.grid_columnconfigure(2, weight=1)
        ctk.CTkButton(
            frame, text=format_clock(segment.start), width=58, height=24,
            font=_font(10), fg_color="transparent",
            text_color=ACCENT, hover_color=BTN_HOVER,
            command=lambda s=segment: self.play_from(s.start),
        ).grid(row=0, column=0, sticky="n", padx=(2, 0), pady=4)
        speaker_label = (
            "★ MỐC" if segment.kind == "bookmark"
            else "✎ Ghi chú" if segment.kind == "note"
            else segment.speaker
        )
        ctk.CTkLabel(
            frame, text=speaker_label, font=_font(11, bold=True),
            text_color=self._speaker_color(segment.speaker), width=118,
            anchor="nw", wraplength=112, justify="left",
        ).grid(row=0, column=1, sticky="nw", padx=(2, 6), pady=6)
        confidence = ""
        if segment.confidence is not None and segment.confidence < 0.55:
            confidence = "  ⚠ nghe chưa rõ, nên rà soát"
        ctk.CTkLabel(
            frame, text=segment.text + confidence, font=_font(12),
            anchor="nw", wraplength=500, justify="left",
        ).grid(row=0, column=2, sticky="nw", pady=6)
        ctk.CTkButton(
            frame, text="✎", width=28, height=24, fg_color="transparent",
            text_color=MUTED,
            hover_color=BTN_HOVER,
            command=lambda s=segment: self.edit_segment(s),
        ).grid(row=0, column=3, sticky="n", pady=4)
        ctk.CTkButton(
            frame, text="✕", width=28, height=24, fg_color="transparent",
            text_color=RECORD_RED, hover_color=BTN_HOVER,
            command=lambda s=segment: self.delete_segment(s),
        ).grid(row=0, column=4, sticky="n", pady=4)
        self._segment_rows[segment.id] = frame

    def _scroll_transcript_to_end(self) -> None:
        try:
            canvas = self.transcript_frame._parent_canvas
            self.root.after(60, lambda: canvas.yview_moveto(1.0))
        except Exception:
            pass

    def edit_segment(self, segment: Segment) -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("Sửa nội dung phát biểu")
        _dw, _dh = scaled_dialog_size(620, 360, self.ui_scale, self.screen_width, self.screen_height)
        dialog.geometry(f"{_dw}x{_dh}")
        dialog.transient(self.root)
        dialog.grab_set()
        ctk.CTkLabel(dialog, text="Người nói", font=_font(12, bold=True)).pack(
            anchor="w", padx=16, pady=(14, 4))
        speaker_entry = ctk.CTkEntry(dialog, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT)
        speaker_entry.pack(fill="x", padx=16)
        speaker_entry.insert(0, segment.speaker)
        ctk.CTkLabel(dialog, text="Nội dung", font=_font(12, bold=True)).pack(
            anchor="w", padx=16, pady=(12, 4))
        text_box = ctk.CTkTextbox(dialog, wrap="word", font=_font(13), height=130)
        text_box.pack(fill="both", expand=True, padx=16)
        text_box.insert("1.0", segment.text)
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=16, pady=14)

        def save() -> None:
            segment.speaker = speaker_entry.get().strip() or "Chưa xác định"
            segment.text = text_box.get("1.0", "end").strip()
            if segment.speaker not in self.meeting.participants and \
                    segment.speaker != "Chưa xác định":
                self.meeting.participants.append(segment.speaker)
                self.store.save_meeting(self.meeting)
                self._rebuild_participants()
                self._rebuild_speaker_chips()
            self.store.save_segment(
                self.meeting.id, segment, int(segment.start * 100))
            dialog.destroy()
            self._rebuild_transcript()
            self.refresh_minutes_panels(force=True)
            self.set_status("Đã sửa nội dung phát biểu, biên bản đã cập nhật")

        ctk.CTkButton(buttons, text="Lưu", command=save).pack(side="right")
        ctk.CTkButton(
            buttons, text="Hủy", fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=dialog.destroy,
        ).pack(side="right", padx=(0, 8))

    def delete_segment(self, segment: Segment) -> None:
        if not messagebox.askyesno(
                "Xóa đoạn phát biểu",
                f"Xóa đoạn lúc {format_clock(segment.start)} của "
                f"{segment.speaker}?"):
            return
        self.meeting.segments = [
            s for s in self.meeting.segments if s.id != segment.id]
        self.store.delete_segment(segment.id)
        self._rebuild_transcript()
        self.refresh_minutes_panels(force=True)

    def play_from(self, seconds: float) -> None:
        if self.recorder.recording:
            self.set_status("Đang ghi âm, không phát lại cùng lúc.")
            return
        path = self.meeting.audio_path
        if not path or not os.path.exists(path):
            messagebox.showinfo(
                "Chưa có bản ghi", "Cuộc họp này chưa có file ghi âm.")
            return
        if not path.lower().endswith(".wav"):
            messagebox.showinfo(
                "Phát lại",
                "Phát lại trong app chỉ hỗ trợ file WAV do app ghi. "
                f"File gốc tại: {path}")
            return
        try:
            self.player.load(path)
            self.player.play_from(seconds)
            self.set_status(f"Đang phát lại từ {format_clock(seconds)}")
        except Exception as exc:
            messagebox.showerror("Không phát lại được", str(exc))

    # ------------------------------------------------------------------
    # Biên bản trực tiếp / quyết định / thống kê
    # ------------------------------------------------------------------
    def _minutes_user_edited(self) -> bool:
        """Người dùng đã gõ sửa trực tiếp vào ô biên bản chưa?"""
        if not self._last_minutes_rendered:
            return False
        current = self.minutes_text.get("1.0", "end").strip()
        return current != self._last_minutes_rendered.strip()

    def _set_minutes_text(self, content: str) -> None:
        self.minutes_text.delete("1.0", "end")
        self.minutes_text.insert("1.0", content)
        self._last_minutes_rendered = content

    def _set_auto_ai_status(self, text: str) -> None:
        label = getattr(self, "auto_ai_status", None)
        if label is not None:
            label.configure(text=text)

    def refresh_minutes_panels(self, force: bool = False) -> None:
        # Sửa tay thì khóa tự động: không ghi đè bản người dùng đang sửa.
        if self._minutes_user_edited() and not self._auto_ai.manual_lock:
            self._auto_ai.manual_lock = True
            self._set_auto_ai_status(
                "Bạn đang sửa tay: tự viết lại bằng AI tạm dừng để "
                "không ghi đè. Bấm “Lưu bản đã sửa” để giữ bản này.")
        if force or self.auto_minutes_var.get():
            if not self._auto_ai.manual_lock:
                if (self._auto_ai_text
                        and self._auto_ai_meeting_id == self.meeting.id
                        and not self.meeting.summary_override.strip()):
                    # Giữ bản AI gần nhất tới khi lượt tự viết lại kế
                    # tiếp xong, thay vì nhảy về bản theo luật.
                    content = self._auto_ai_text
                else:
                    content = render_minutes_text(
                        self.meeting, self.settings.organization,
                        self.settings.place)
                if content.strip() != self._last_minutes_rendered.strip():
                    self._set_minutes_text(content)
        self._refresh_actions_panel()
        self._refresh_stats_panel()

    # ------------------------------------------------------------------
    # Tự viết lại biên bản bằng AI theo thời gian thực
    # ------------------------------------------------------------------
    def _on_auto_minutes_toggled(self) -> None:
        if self.auto_minutes_var.get():
            # Bật lại: bỏ khóa sửa tay chỉ khi nội dung hiện tại đúng là
            # bản app vừa hiển thị (chưa bị sửa dở).
            if not self._minutes_user_edited():
                self._auto_ai.manual_lock = False
            self._maybe_auto_rewrite()
        else:
            self._set_auto_ai_status(
                "Đã tắt tự viết lại bằng AI; biên bản theo luật vẫn "
                "cập nhật, hoặc bấm “Viết lại bằng AI” khi cần.")

    def _rewrite_via_gemini(self) -> bool:
        return (self.settings.ai_provider == "gemini"
                or online_ai.online_source_of(self.settings)
                == "gemini_live")

    def _auto_ai_online_ready(self) -> bool:
        if self._rewrite_via_gemini():
            # Có khóa Gemini dùng chung là sẵn sàng viết lại; việc chọn
            # Gemini/nguồn streaming ở trên là lựa chọn của người dùng.
            return bool(self.settings.gemini_api_key.strip())
        key, _base, _proxy = online_ai.resolve_endpoint(self.settings)
        return bool(self.settings.online_enabled and key)

    def _maybe_auto_rewrite(self) -> None:
        """Gọi định kỳ (poll/câu mới): chạy lượt tự viết lại nếu đủ điều kiện."""
        if self.ai_running:
            return
        if self._minutes_user_edited():
            if not self._auto_ai.manual_lock:
                self._auto_ai.manual_lock = True
                self._set_auto_ai_status(
                    "Bạn đang sửa tay: tự viết lại bằng AI tạm dừng để "
                    "không ghi đè.")
            return
        ready = self._auto_ai_online_ready()
        quota = True
        if ready and not self._rewrite_via_gemini():
            quota = online_ai.chat_quota_left()
        if not should_auto_rewrite(
                self._auto_ai,
                now=time.time(),
                segment_count=len(self.meeting.speech_segments),
                word_count=self.meeting.word_count,
                recording=self.recorder.recording,
                enabled=bool(self.auto_minutes_var.get()),
                online_ready=ready,
                quota_left=quota):
            if (self.recorder.recording and self.auto_minutes_var.get()
                    and ready and not quota
                    and not self._auto_ai.manual_lock):
                self._set_auto_ai_status(
                    "Đã chạm trần lượt viết lại miễn phí hôm nay: giữ "
                    "biên bản theo luật, không gọi AI nữa.")
            return
        self._start_auto_rewrite()

    def _start_auto_rewrite(self) -> None:
        meeting_snapshot = copy.deepcopy(self.meeting)
        meeting_id = self.meeting.id
        segment_count = len(self.meeting.speech_segments)
        self._auto_ai.mark_started(time.time(), segment_count)
        self.ai_running = True
        self._set_auto_ai_status("Đang viết lại biên bản bằng AI...")
        self._set_online_light("sending")
        settings = self.settings
        if self._rewrite_via_gemini():
            def worker() -> None:
                try:
                    text = ai_summary.rewrite_minutes_with_gemini(
                        meeting_snapshot, settings.organization,
                        settings.gemini_api_key, settings.gemini_model,
                        on_model_used=lambda m: self.events.put(
                            ("gemini_model_resolved", m)))
                    self.events.put(("auto_ai_done", (meeting_id, text)))
                except Exception as exc:
                    self.events.put(("auto_ai_error", str(exc)))
        else:
            key, base_url, _proxy = online_ai.resolve_endpoint(settings)

            def worker() -> None:
                try:
                    text = online_ai.rewrite_minutes_groq(
                        meeting_snapshot,
                        organization=settings.organization,
                        place=settings.place,
                        api_key=key,
                        model=settings.groq_chat_model,
                        base_url=base_url,
                        client_id=settings.client_id)
                    self.events.put(("auto_ai_done", (meeting_id, text)))
                except Exception as exc:
                    self.events.put(("auto_ai_error", str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def _refresh_actions_panel(self) -> None:
        for child in self.actions_frame.winfo_children():
            child.destroy()
        live = build_live_minutes(self.meeting)
        done_map = self.store.action_done_map(self.meeting.id)
        row = 0

        def heading(text: str) -> None:
            nonlocal row
            ctk.CTkLabel(
                self.actions_frame, text=text, font=_font(13, bold=True),
                text_color=ACCENT,
            ).grid(row=row, column=0, sticky="w", padx=8, pady=(12, 6))
            row += 1

        def bullet(text: str) -> None:
            nonlocal row
            ctk.CTkLabel(
                self.actions_frame, text=f"• {text}", font=_font(12),
                wraplength=360, justify="left", anchor="w",
            ).grid(row=row, column=0, sticky="ew", padx=10, pady=2)
            row += 1

        heading("✅ Nội dung đã thống nhất / quyết định")
        if live.decisions:
            for decision in live.decisions:
                bullet(decision.text)
        else:
            bullet("Chưa ghi nhận. Khi cuộc họp nói “thống nhất…”, "
                   "“quyết định…”, nội dung sẽ tự xuất hiện tại đây.")

        heading("📌 Việc cần làm (tự bóc tách)")
        if live.actions:
            for action in live.actions:
                action.done = done_map.get(action.key, False)
                detail = action.text
                if action.assignee:
                    detail += f"\n   👤 {action.assignee}"
                if action.deadline:
                    detail += f"   ⏰ {action.deadline}"
                var = ctk.BooleanVar(value=action.done)
                check = ctk.CTkCheckBox(
                    self.actions_frame, text=detail, variable=var,
                    font=_font(12),
                    command=lambda a=action, v=var: self._toggle_action(a, v),
                )
                check.grid(row=row, column=0, sticky="ew", padx=10, pady=4)
                row += 1
        else:
            bullet("Chưa ghi nhận. Khi có câu “giao cho…”, “đề nghị… thực "
                   "hiện trước ngày…”, việc sẽ tự vào danh sách kèm người "
                   "phụ trách và thời hạn.")

        if live.issues:
            heading("⚠ Khó khăn, vướng mắc, kiến nghị")
            for item in live.issues:
                bullet(item)
        if live.questions:
            heading("❓ Nội dung cần làm rõ")
            for item in live.questions:
                bullet(item)
        if live.highlights:
            heading("★ Mốc quan trọng đã đánh dấu")
            for item in live.highlights:
                bullet(item)

    def _toggle_action(self, action, var) -> None:
        self.store.set_action_done(self.meeting.id, action.key, bool(var.get()))
        self.set_status("Đã cập nhật trạng thái việc cần làm")

    def _refresh_stats_panel(self) -> None:
        for child in self.stats_frame.winfo_children():
            child.destroy()
        meeting = self.meeting
        row = 0

        def heading(text: str) -> None:
            nonlocal row
            ctk.CTkLabel(
                self.stats_frame, text=text, font=_font(13, bold=True),
                text_color=ACCENT,
            ).grid(row=row, column=0, sticky="w", padx=8, pady=(12, 6))
            row += 1

        def line(text: str) -> None:
            nonlocal row
            ctk.CTkLabel(
                self.stats_frame, text=text, font=_font(12),
                wraplength=360, justify="left", anchor="w",
            ).grid(row=row, column=0, sticky="ew", padx=10, pady=2)
            row += 1

        heading("📝 Tóm tắt tự động")
        summary = extractive_summary(meeting)
        if summary:
            for item in summary:
                line(f"• {item}")
        else:
            line("Tóm tắt sẽ hiện dần khi cuộc họp có nội dung phát biểu.")

        heading("📊 Thống kê cuộc họp")
        duration = (self.recorder.elapsed if self.recorder.recording
                    else meeting.duration_sec)
        line(f"Thời lượng ghi âm: {format_clock(duration)}")
        line(f"Số câu phát biểu: {len(meeting.speech_segments)}")
        line(f"Tổng số từ: {meeting.word_count}")
        live = build_live_minutes(meeting)
        line(f"Quyết định đã ghi nhận: {len(live.decisions)}")
        line(f"Việc cần làm: {len(live.actions)}")
        speaking = meeting.speaking_time()
        if speaking:
            heading("🗣 Thời gian phát biểu theo người")
            total = sum(speaking.values()) or 1.0
            for name, seconds in speaking.items():
                bar = "█" * max(1, int(seconds / total * 18))
                line(f"{name}: {format_clock(seconds)} "
                     f"({seconds / total * 100:.0f}%) {bar}")

    def save_minutes_override(self) -> None:
        content = self.minutes_text.get("1.0", "end").strip()
        if not content:
            return
        self.meeting.summary_override = content
        self._auto_ai.manual_lock = True
        self._last_minutes_rendered = content
        self.auto_minutes_var.set(False)
        self._set_auto_ai_status(
            "Đã khóa bản bạn sửa: AI sẽ không tự ghi đè bản này.")
        self.store.save_meeting(self.meeting)
        self.set_status(
            "Đã lưu bản biên bản bạn sửa; AI sẽ không tự ghi đè bản này. "
            "Xuất Word sẽ dùng bản này.")

    def rewrite_with_ai(self) -> None:
        if self.ai_running:
            messagebox.showinfo(
                "Đang viết lại", "AI đang viết lại biên bản, hãy chờ hoặc bấm Hủy.")
            return
        if self.recorder.recording:
            # Đang họp: viết lại ngay theo chép lời tới thời điểm này,
            # không mở hộp thoại chờ; các lượt tự động vẫn tiếp tục sau.
            if self._auto_ai.manual_lock or self._minutes_user_edited():
                self._auto_ai.manual_lock = True
                messagebox.showinfo(
                    "Bạn đang sửa tay",
                    "Biên bản đang có bản sửa tay nên AI không ghi đè. "
                    "Bấm “Lưu bản đã sửa” để giữ, hoặc tắt/bật lại công "
                    "tắc tự viết lại sau khi hoàn tất sửa.")
                return
            if not self._auto_ai_online_ready():
                messagebox.showinfo(
                    "Chưa sẵn sàng AI online",
                    "Hãy bật AI online và cấu hình nguồn API trong Cài "
                    "đặt để viết lại biên bản trong lúc họp.")
                self.open_settings()
                return
            if not self.meeting.speech_segments:
                messagebox.showwarning(
                    "Chưa có nội dung",
                    "Cuộc họp chưa có nội dung phát biểu.")
                return
            self.sync_form()
            self._start_auto_rewrite()
            return
        if not self.meeting.speech_segments:
            messagebox.showwarning(
                "Chưa có nội dung", "Cuộc họp chưa có nội dung phát biểu.")
            return
        self.sync_form()
        if self._rewrite_via_gemini():
            self._rewrite_with_gemini()
        else:
            self._rewrite_with_groq()

    def _rewrite_with_groq(self) -> None:
        """Viết lại bằng nguồn API online miễn phí đang chọn (Cloudflare/Groq)."""
        key, _base_url, _using_proxy = online_ai.resolve_endpoint(
            self.settings)
        if not self.settings.online_enabled or not key:
            source = online_ai.online_source_label(self.settings)
            if online_ai.online_source_of(self.settings) == "groq":
                guide = (
                    "Bạn đang chọn nguồn Groq (khóa cá nhân) nhưng chưa "
                    "có khóa. Vào Cài đặt dán khóa Groq miễn phí (tạo tại "
                    "console.groq.com/keys, không cần thẻ thanh toán), "
                    "hoặc chuyển nguồn sang Cloudflare Workers AI (máy "
                    "chủ chung) để dùng ngay không cần khóa riêng.")
            else:
                guide = (
                    "Bạn đang chọn nguồn Cloudflare Workers AI (máy chủ "
                    "chung) nhưng chưa có mã truy cập chung. Vào Cài đặt "
                    "kiểm tra địa chỉ + mã truy cập máy chủ chung, hoặc "
                    "chuyển nguồn sang Groq (khóa cá nhân).")
            messagebox.showinfo(
                "Chưa bật AI online miễn phí",
                f"Nguồn API đang chọn: {source}. {guide} "
                "Máy cơ quan yếu không chạy AI cục bộ nữa; chưa có mạng "
                "thì biên bản trực tiếp theo luật ở cột phải vẫn dùng và "
                "xuất Word được.")
            self.open_settings()
            return
        self._run_rewrite_worker()

    def _run_rewrite_worker(self) -> None:
        self.ai_cancel = threading.Event()
        self.ai_running = True
        self.ai_button.configure(state="disabled")
        source = online_ai.online_source_label(self.settings)
        self._open_ai_progress(
            f"Đang viết lại biên bản bằng AI online miễn phí ({source})...")
        meeting = self.meeting
        settings = self.settings
        cancel = self.ai_cancel
        key, base_url, _using_proxy = online_ai.resolve_endpoint(settings)

        def progress(done, total, message):
            self.events.put(("ai_progress", (done, total, message)))

        def worker() -> None:
            try:
                text = online_ai.rewrite_minutes_groq(
                    meeting,
                    organization=settings.organization,
                    place=settings.place,
                    api_key=key,
                    model=settings.groq_chat_model,
                    progress=progress, cancel=cancel,
                    base_url=base_url,
                    client_id=settings.client_id)
                self.events.put(("ai_done", text))
            except online_ai.RewriteCancelled:
                self.events.put(("ai_cancelled", None))
            except Exception as exc:
                if getattr(exc, "shared_busy", False):
                    self.events.put(("shared_busy", None))
                self.events.put(
                    ("ai_error",
                     f"Viết lại bằng AI online chưa được: {exc}\n\n"
                     "Biên bản trực tiếp theo luật ở cột phải vẫn nguyên "
                     "vẹn, xuất Word được ngay. Có mạng lại thì bấm viết "
                     "lại lần nữa."))

        threading.Thread(target=worker, daemon=True).start()

    def _rewrite_with_gemini(self) -> None:
        if not self.settings.gemini_api_key.strip():
            messagebox.showinfo(
                "Chưa có khóa Gemini",
                "Bạn đang chọn Gemini nhưng chưa nhập khóa API dùng "
                "chung. Vào Cài đặt để nhập khóa, hoặc chuyển sang AI "
                "online miễn phí (Cloudflare/Groq).")
            self.open_settings()
            return
        if not messagebox.askyesno(
                "Gửi nội dung cho AI",
                "Toàn bộ bản chép lời sẽ được gửi tới Google Gemini để viết "
                "lại thành biên bản chuẩn hành chính.\n\n"
                "Chỉ tiếp tục nếu nội dung cuộc họp được phép gửi ra ngoài. "
                "Tiếp tục?"):
            return
        self.ai_running = True
        self.ai_button.configure(state="disabled")
        self.set_status("Đang viết lại biên bản bằng Gemini...")
        meeting = self.meeting
        settings = self.settings

        def worker() -> None:
            try:
                text = ai_summary.rewrite_minutes_with_gemini(
                    meeting, settings.organization,
                    settings.gemini_api_key, settings.gemini_model,
                    on_model_used=lambda m: self.events.put(
                        ("gemini_model_resolved", m)))
                self.events.put(("ai_done", text))
            except Exception as exc:
                self.events.put(("ai_error", f"Viết lại bằng Gemini thất bại: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _open_ai_progress(self, note: str = "") -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("AI đang viết lại biên bản")
        _dw, _dh = scaled_dialog_size(520, 210, self.ui_scale, self.screen_width, self.screen_height)
        dialog.geometry(f"{_dw}x{_dh}")
        dialog.transient(self.root)
        dialog.protocol("WM_DELETE_WINDOW", self._cancel_ai)
        ctk.CTkLabel(
            dialog,
            text=note or (
                "Đang viết lại bằng AI online miễn phí, máy này "
                "chỉ hiển thị kết quả nên không tốn sức máy."),
            font=_font(12), wraplength=470, justify="left",
        ).pack(padx=20, pady=(18, 8), anchor="w")
        self.ai_progress_label = ctk.CTkLabel(
            dialog, text="Đang chuẩn bị...", font=_font(12))
        self.ai_progress_label.pack(padx=20, anchor="w")
        self.ai_progress_bar = ctk.CTkProgressBar(dialog, width=470, progress_color=ACCENT, fg_color=BTN_SOFT)
        self.ai_progress_bar.set(0)
        self.ai_progress_bar.pack(padx=20, pady=12)
        ctk.CTkButton(
            dialog, text="Hủy viết lại", fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=self._cancel_ai,
        ).pack(pady=(2, 16))
        self.ai_progress_dialog = dialog

    def _cancel_ai(self) -> None:
        self.ai_cancel.set()
        if self.ai_progress_label is not None:
            self.ai_progress_label.configure(
                text="Đang hủy, chờ đoạn hiện tại dừng lại...")

    def _close_ai_progress(self) -> None:
        self.ai_running = False
        self.ai_button.configure(state="normal")
        if self.ai_progress_dialog is not None:
            try:
                self.ai_progress_dialog.destroy()
            except Exception:
                pass
            self.ai_progress_dialog = None
            self.ai_progress_bar = None
            self.ai_progress_label = None

    # ------------------------------------------------------------------
    # Nhập file / chuyển lại / xuất bản
    # ------------------------------------------------------------------
    def import_audio(self) -> None:
        if self.recorder.recording or self.busy_file:
            messagebox.showwarning(
                "Đang bận", "Hãy chờ tác vụ hiện tại hoàn tất.")
            return
        path = filedialog.askopenfilename(
            title="Chọn file ghi âm cuộc họp (điện thoại, PC, máy ghi âm...)",
            filetypes=import_filetypes(),
        )
        if not path:
            return
        self.sync_form()
        previous = self.meeting
        meeting = Meeting(
            title=os.path.splitext(os.path.basename(path))[0] or "Cuộc họp nhập từ file",
            template=self.settings.template,
            chair=self.settings.default_chair,
            secretary=self.settings.default_secretary,
            participants=list(previous.participants),
        )
        # Mọi định dạng đều được giải mã/chuẩn hóa về WAV 16 kHz mono để
        # phát lại, tách người nói và chép lại cuối buổi hoạt động như
        # bản ghi trực tiếp.
        stored_path = os.path.join(
            self.store.audio_dir(), f"{meeting.id}.wav")
        self.busy_file = True
        self.record_status.configure(
            text="Đang đọc và chuẩn hóa file ghi âm...", text_color=AMBER)
        self.set_status(f"Đang nhập file: {os.path.basename(path)}")

        def worker() -> None:
            try:
                duration = normalize_to_wav(path, stored_path)
                self.events.put(
                    ("import_ready", (meeting, stored_path, duration,
                                      os.path.basename(path))))
            except AudioImportError as exc:
                self.events.put(("import_error", str(exc)))
            except Exception as exc:
                self.events.put((
                    "import_error",
                    f"Không nhập được file “{os.path.basename(path)}”: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def retranscribe_all(self) -> None:
        if self.recorder.recording or self.busy_file:
            messagebox.showwarning(
                "Đang bận", "Hãy chờ tác vụ hiện tại hoàn tất.")
            return
        path = self.meeting.audio_path
        if not path or not os.path.exists(path):
            messagebox.showinfo(
                "Chưa có bản ghi", "Cuộc họp này chưa có file ghi âm.")
            return
        if not messagebox.askyesno(
                "Chuyển lại toàn bộ",
                "App sẽ chuyển lại toàn bộ file ghi âm bằng chế độ chính xác "
                "nhất và thay bản chép lời hiện tại (ghi chú, mốc quan trọng "
                "và tên người nói theo mốc thời gian được giữ lại).\n\n"
                "Quá trình này có thể mất vài phút với cuộc họp dài. Tiếp tục?"):
            return
        self._transcribe_file_async(self.meeting, path, replace=True)

    def _transcribe_file_async(self, meeting: Meeting, path: str,
                               replace: bool, final_pass: bool = False) -> None:
        self.busy_file = True
        self._file_cancel = threading.Event()
        cancel = self._file_cancel
        self.record_status.configure(
            text=("Đang chép lại chính xác cuối buổi..." if final_pass
                  else "Đang chuyển file ghi âm..."), text_color=AMBER)
        if replace:
            self._show_final_dialog(final_pass)
        old_speech = list(meeting.speech_segments)
        collected: list[Segment] = []

        def worker() -> None:
            try:
                duration = transcribe_file(
                    self.models, path, self.settings.model,
                    self.settings.device, 5, self.settings.glossary,
                    on_segment=collected.append,
                    on_status=lambda text: self.events.put(
                        ("final_progress", text)),
                    cancel_event=cancel,
                )
                if replace and old_speech:
                    assign_speakers(collected, old_speech)
                self.events.put(
                    ("file_done", (meeting.id, collected, duration, replace)))
            except TranscriptionCancelled:
                self.events.put(("file_cancelled", replace))
            except Exception as exc:
                self.events.put(("file_error", (str(exc), replace)))

        threading.Thread(target=worker, daemon=True).start()

    def _show_final_dialog(self, final_pass: bool) -> None:
        self._close_final_dialog()
        dialog = ctk.CTkToplevel(self.root)
        dialog.title("Chép lại chính xác")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        ctk.CTkLabel(
            dialog,
            text=("Đang chép lại toàn bộ bản ghi ở độ chính xác cao nhất "
                  "(beam 5).\nBản chép trực tiếp vẫn được giữ nguyên cho "
                  "tới khi lượt này xong; hủy giữa chừng không mất chữ."),
            font=_font(12), justify="left", wraplength=440,
        ).pack(padx=16, pady=(14, 6))
        self._final_dialog_label = ctk.CTkLabel(
            dialog, text="Đang chuẩn bị...", font=_font(11), text_color=MUTED)
        self._final_dialog_label.pack(padx=16, pady=(0, 8))
        ctk.CTkButton(
            dialog, text="Hủy chép lại, giữ bản trực tiếp",
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self._file_cancel.set,
        ).pack(padx=16, pady=(0, 14))
        dialog.protocol("WM_DELETE_WINDOW", self._file_cancel.set)
        self._final_dialog = dialog

    def _close_final_dialog(self) -> None:
        if self._final_dialog is not None:
            try:
                self._final_dialog.destroy()
            except Exception:
                pass
            self._final_dialog = None
            self._final_dialog_label = None

    def export(self, kind: str) -> None:
        self.sync_form()
        if not self.meeting.segments and kind != "csv":
            messagebox.showwarning(
                "Chưa có nội dung",
                "Cuộc họp chưa có nội dung để xuất bản.")
            return
        try:
            path = exporter.export_meeting(
                self.meeting, kind, self.store.export_dir(),
                self.settings.organization, self.settings.place)
        except Exception as exc:
            messagebox.showerror("Xuất bản thất bại", str(exc))
            return
        self.set_status(f"Đã xuất: {path}")
        if messagebox.askyesno(
                "Xuất bản thành công",
                f"Đã tạo file:\n{path}\n\nMở thư mục chứa file?"):
            self._open_folder(os.path.dirname(path))

    @staticmethod
    def _open_folder(path: str) -> None:
        try:
            if os.name == "nt":
                os.startfile(path)  # noqa: S606 - mở thư mục xuất bản của app
            else:
                import subprocess

                subprocess.Popen(["xdg-open", path])
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Cài đặt
    # ------------------------------------------------------------------
    def _check_groq(self, source: str, groq_key: str,
                    proxy_url: str, proxy_token: str,
                    gemini_key: str = "") -> None:
        """Kiểm tra đúng nguồn API đang chọn trên dòng chuyển nguồn.

        Dùng giá trị đang hiện trong các ô nhập của Cài đặt (kể cả chưa
        bấm Lưu) để người dùng thử ngay sau khi chuyển nguồn/dán khóa.
        """
        source = source if source in online_ai.ONLINE_SOURCES else "cloudflare"
        label = online_ai.ONLINE_SOURCE_LABELS[source]
        if source == "gemini_live":
            entered_gemini = (gemini_key or "").strip()
            self.events.put((
                "groq_status",
                f"Đang kiểm tra kết nối {label} (bắt tay phiên "
                "streaming, không gửi âm thanh)..."))

            def gemini_worker() -> None:
                try:
                    model = gemini_live.check_gemini_live(entered_gemini)
                except Exception as exc:
                    self.events.put((
                        "groq_status",
                        f"Kiểm tra {label} chưa được: {exc}"))
                    return
                self.events.put((
                    "groq_status",
                    f"Kết nối {label} thành công (mô hình {model}). "
                    "Chữ sẽ hiện ngay khi đang nói. "
                    + online_ai.usage_summary("gemini_live")))

            threading.Thread(target=gemini_worker, daemon=True).start()
            return
        entered_key = (groq_key or "").strip()
        if source == "groq":
            key, base_url = entered_key, online_ai.GROQ_BASE
            if not key:
                self.events.put((
                    "groq_status",
                    "Đang chọn nguồn Groq (khóa cá nhân) nhưng ô khóa còn "
                    "trống. Tạo khóa miễn phí tại console.groq.com/keys "
                    "rồi dán vào ô \"Khóa API Groq cá nhân\", hoặc chuyển "
                    "nguồn sang Cloudflare Workers AI (máy chủ chung)."))
                return
        else:
            url = (proxy_url or "").strip() or self.settings.proxy_url
            key = (proxy_token or "").strip()
            base_url = url.rstrip("/") + "/v1"
            if not key:
                self.events.put((
                    "groq_status",
                    "Đang chọn nguồn Cloudflare Workers AI (máy chủ chung) "
                    "nhưng chưa có mã truy cập chung. Kiểm tra địa chỉ + "
                    "mã truy cập máy chủ chung trong Cài đặt, hoặc chuyển "
                    "nguồn sang Groq (khóa cá nhân)."))
                return
        self.events.put((
            "groq_status", f"Đang kiểm tra kết nối {label}..."))

        def worker() -> None:
            try:
                models, rate_limit = online_ai.check_online(
                    key, base_url=base_url,
                    client_id=self.settings.client_id)
            except Exception as exc:
                hint = ""
                if source == "groq" and entered_key:
                    hint = (f" (khóa đã dán dài {len(entered_key)} ký tự, "
                            f"bắt đầu bằng gsk_: "
                            f"{'có' if entered_key.startswith('gsk_') else 'không'}; "
                            "khóa Groq chuẩn dài khoảng 56 ký tự; "
                            f"4 ký tự cuối app nhận: ...{entered_key[-4:]})")
                self.events.put((
                    "groq_status",
                    f"Kiểm tra {label} chưa được: {exc}{hint}"))
                return
            stt_ok = self.settings.groq_stt_model in models
            chat_ok = self.settings.groq_chat_model in models
            self.events.put((
                "groq_status",
                f"Kết nối {label} thành công. "
                + ("Mô hình chép lời và viết lại đều có trong gói Free. "
                   if stt_ok and chat_ok else
                   f"Lưu ý: chép lời={'có' if stt_ok else 'không thấy'}, "
                   f"viết lại={'có' if chat_ok else 'không thấy'} "
                   "trong danh sách mô hình của nguồn này. ")
                + online_ai.usage_summary(
                    source,
                    rate_limit if source == "groq" else None)))

        threading.Thread(target=worker, daemon=True).start()

    def _show_shared_busy_dialog(self) -> None:
        """API dùng chung đang bận: khung đăng ký khóa Groq cá nhân."""
        if self._shared_busy_dialog is not None:
            try:
                self._shared_busy_dialog.lift()
                return
            except Exception:
                self._shared_busy_dialog = None
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("API dùng chung đang có người sử dụng")
        _dw, _dh = scaled_dialog_size(
            560, 430, self.ui_scale, self.screen_width, self.screen_height)
        dialog.geometry(f"{_dw}x{_dh}")
        dialog.transient(self.root)
        self._shared_busy_dialog = dialog

        def close() -> None:
            self._shared_busy_dialog = None
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", close)
        ctk.CTkLabel(
            dialog,
            text="API dùng chung đang có người sử dụng",
            font=_font(15, bold=True), text_color=TEXT,
        ).pack(padx=20, pady=(18, 6), anchor="w")
        ctk.CTkLabel(
            dialog,
            text="API dùng chung của nhóm (Cloudflare) chỉ phục vụ một máy tại "
                 "một thời điểm để không tranh hạn mức miễn phí. Bạn "
                 "không cần chờ: hãy tạo khóa Groq miễn phí của riêng "
                 "bạn (không cần thẻ thanh toán, không phát sinh phí) "
                 "rồi dán vào ô dưới. App sẽ lưu khóa riêng trên máy "
                 "này (mã hóa) và chuyển nguồn API sang Groq (khóa cá "
                 "nhân). Địa chỉ + mã máy chủ chung Cloudflare vẫn được "
                 "giữ nguyên, bạn chuyển qua lại các nguồn trong Cài "
                 "đặt bất cứ lúc nào.\n\n"
                 "Các bước:\n"
                 "1. Bấm nút mở trang tạo khóa, đăng nhập Groq.\n"
                 "2. Bấm Create API Key, đặt tên bất kỳ, bấm Copy.\n"
                 "3. Quay lại đây, dán khóa vào ô dưới và bấm Lưu.",
            font=_font(12), text_color=MUTED,
            wraplength=510, justify="left",
        ).pack(padx=20, anchor="w")

        def open_keys_page() -> None:
            import webbrowser

            webbrowser.open("https://console.groq.com/keys")

        ctk.CTkButton(
            dialog, text="🌐 Mở trang tạo khóa Groq miễn phí",
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=open_keys_page,
        ).pack(padx=20, pady=(14, 8), anchor="w")
        key_entry = ctk.CTkEntry(
            dialog, fg_color=CARD_ALT, border_color=BORDER,
            text_color=TEXT, placeholder_text="Để trống khi dùng máy chủ chung",
            show="•", width=510)
        key_entry.pack(padx=20, anchor="w")
        status = ctk.CTkLabel(
            dialog, text="", font=_font(11), text_color=RECORD_RED,
            wraplength=510, justify="left")
        status.pack(padx=20, pady=(6, 0), anchor="w")

        def save_personal_key() -> None:
            key = key_entry.get().strip()
            if not key:
                status.configure(
                    text="Hãy dán khóa Groq cá nhân vào ô trên trước.")
                return
            self.settings.groq_api_key = key
            self.settings.online_source = "groq"
            self.settings.use_personal_api = True
            # Không xóa địa chỉ/mã máy chủ chung: chuyển lại nguồn
            # Cloudflare trong Cài đặt là dùng ngay.
            self.settings.online_enabled = True
            save_settings(self.settings)
            # Đang ghi âm thì chuyển ngay sang khóa cá nhân.
            self.transcriber.update_online_config(self._online_config())
            self._refresh_mode_badge()
            self.set_status(
                "Đã lưu khóa Groq cá nhân và chuyển nguồn API sang Groq. "
                "Muốn quay lại máy chủ chung Cloudflare, vào Cài đặt "
                "chuyển dòng nguồn API.")
            close()

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=20, pady=(14, 18))
        ctk.CTkButton(
            buttons, text="Lưu khóa cá nhân và dùng ngay",
            command=save_personal_key).pack(side="right")
        ctk.CTkButton(
            buttons, text="Để sau", fg_color=BTN_SOFT,
            hover_color=BTN_HOVER, text_color=TEXT,
            command=close).pack(side="right", padx=(0, 8))

    def open_settings(self) -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("Cài đặt")
        _dw, _dh = scaled_dialog_size(640, 720, self.ui_scale, self.screen_width, self.screen_height)
        dialog.geometry(f"{_dw}x{_dh}")
        dialog.transient(self.root)
        dialog.grab_set()
        body = ctk.CTkScrollableFrame(dialog, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=12)
        body.grid_columnconfigure(0, weight=1)

        def label(row, text):
            ctk.CTkLabel(body, text=text, font=_font(12, bold=True)).grid(
                row=row, column=0, sticky="w", pady=(10, 4))

        def entry(row, value, placeholder="", show=None):
            widget = ctk.CTkEntry(body, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT, placeholder_text=placeholder, show=show)
            widget.grid(row=row, column=0, sticky="ew")
            if value:
                widget.insert(0, value)
            return widget

        label(0, "Tên cơ quan (hiện trên biên bản Word)")
        org_entry = entry(1, self.settings.organization)
        label(2, "Địa danh ký biên bản")
        place_entry = entry(3, self.settings.place)
        label(4, "Chủ trì mặc định")
        chair_entry = entry(5, self.settings.default_chair)
        label(6, "Thư ký mặc định")
        secretary_entry = entry(7, self.settings.default_secretary)
        label(8, "Từ điển thuật ngữ (giúp nhận diện đúng tên riêng, viết tắt)")
        glossary_box = ctk.CTkTextbox(body, wrap="word", font=_font(12), height=90)
        glossary_box.grid(row=9, column=0, sticky="ew")
        glossary_box.insert("1.0", self.settings.glossary)

        label(10, "Viết lại biên bản bằng AI")
        provider_labels = {
            "auto": "Tự động: AI online miễn phí (Cloudflare/Groq) khi có Wi-Fi - khuyến nghị",
            "groq": "AI online miễn phí theo nguồn đã chọn ở dưới (cần Wi-Fi)",
            "gemini": "Gemini (cần mạng và khóa API)",
        }
        provider_var = ctk.StringVar(
            value=provider_labels.get(
                self.settings.ai_provider, provider_labels["auto"]))
        ctk.CTkOptionMenu(body, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=list(provider_labels.values()),
            variable=provider_var, font=_font(12),
        ).grid(row=11, column=0, sticky="ew")
        ctk.CTkLabel(
            body,
            text="Chép lời và viết lại đều do AI online miễn phí làm khi "
                 "có Wi-Fi, máy cơ quan yếu không phải chạy AI cục bộ. "
                 "Có ba nguồn miễn phí để chuyển qua lại ở dòng \"Nguồn "
                 "API online\" bên dưới: Cloudflare Workers AI (máy chủ "
                 "chung của nhóm), Groq (khóa cá nhân) và Gemini "
                 "Transcribe Live (streaming thật). Mất mạng thì biên bản "
                 "trực tiếp theo luật ở cột phải vẫn dùng và xuất Word "
                 "được.",
            font=_font(11), text_color=MUTED,
            wraplength=560, justify="left",
        ).grid(row=12, column=0, sticky="w", pady=(4, 0))

        online_var = ctk.BooleanVar(value=self.settings.online_enabled)
        ctk.CTkSwitch(
            body,
            text="Bật AI online MIỄN PHÍ khi có Wi-Fi - tự chuyển offline khi mất mạng/hết hạn mức",
            variable=online_var, font=_font(12, bold=True),
        ).grid(row=13, column=0, sticky="w", pady=(16, 4))
        ctk.CTkLabel(
            body,
            text="Các nguồn đều miễn phí: Cloudflare/Groq chép lời "
                 "Whisper Large v3 Turbo và viết lại bằng Qwen; Gemini "
                 "Transcribe Live hiện chữ ngay khi đang nói. "
                 "Khóa Groq cá nhân tạo tại console.groq.com/keys "
                 "(không cần thẻ thanh toán nên không thể phát sinh "
                 "phí). Khi bật, âm thanh/nội dung họp được gửi tới "
                 "nguồn API đang chọn lúc có mạng; hết hạn mức miễn phí "
                 "hoặc mất mạng, app tự quay về xử lý offline trên máy. "
                 "Cuộc họp nhạy cảm thì tắt mục này.",
            font=_font(11), text_color=MUTED,
            wraplength=560, justify="left",
        ).grid(row=14, column=0, sticky="w")
        label(15, "Nguồn API online miễn phí (chuyển qua lại tại đây)")
        source_labels = online_ai.ONLINE_SOURCE_LABELS
        source_var = ctk.StringVar(
            value=source_labels[online_ai.online_source_of(self.settings)])
        source_hint = ctk.CTkLabel(
            body, text="", font=_font(11), text_color=MUTED,
            wraplength=560, justify="left")

        def selected_source() -> str:
            return next(
                (key for key, value in source_labels.items()
                 if value == source_var.get()), "cloudflare")

        def refresh_source_hint(_value=None) -> None:
            if selected_source() == "gemini_live":
                text = (
                    "Đang dùng Gemini Transcribe Live: chữ hiện ngay "
                    "khi đang nói (streaming thật), phiên tự nối mỗi "
                    "10 phút. Dùng khóa Gemini dùng chung ở mục ngay "
                    "dưới. Lưu ý dữ liệu "
                    "gói miễn phí có thể được Google dùng để cải "
                    "thiện sản phẩm; họp nhạy cảm cân nhắc. Lỗi/mất "
                    "mạng app tự về đường chép dự phòng.")
            elif selected_source() == "groq":
                text = (
                    "Đang dùng Groq bằng khóa cá nhân ở ô dưới. Địa chỉ "
                    "+ mã máy chủ chung Cloudflare vẫn được giữ nguyên, "
                    "chuyển lại là dùng ngay. Bấm \"Kiểm tra kết nối "
                    "online\" để thử đúng nguồn Groq.")
            else:
                text = (
                    "Đang dùng máy chủ chung Cloudflare Workers AI "
                    "(địa chỉ + mã truy cập điền sẵn ở dưới, không cần "
                    "khóa riêng). Khóa Groq cá nhân nếu đã dán vẫn được "
                    "giữ nguyên. Bấm \"Kiểm tra kết nối online\" để thử "
                    "đúng nguồn Cloudflare.")
            source_hint.configure(text=text)
            # Chỉ hiện trường của nguồn đang chọn, ẩn nguồn còn lại;
            # giá trị đã nhập vẫn nằm trong widget nên không mất.
            if self.groq_status_label is not None:
                try:
                    self.groq_status_label.configure(
                        text=online_ai.usage_summary(selected_source()))
                except Exception:
                    pass  # nhãn của hộp thoại Cài đặt lần trước đã đóng
            visible = online_ai.source_fields_visible(selected_source())
            for name, frame in source_frames.items():
                if visible[name]:
                    frame.grid(row=18, column=0, sticky="ew")
                else:
                    frame.grid_remove()

        ctk.CTkSegmentedButton(
            body, values=list(source_labels.values()),
            variable=source_var, font=_font(11),
            fg_color=BTN_SOFT, selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BTN_SOFT, unselected_hover_color=BTN_HOVER,
            text_color=TEXT, command=refresh_source_hint,
        ).grid(row=16, column=0, sticky="ew")
        source_hint.grid(row=17, column=0, sticky="w", pady=(4, 0))

        def source_frame() -> ctk.CTkFrame:
            frame = ctk.CTkFrame(body, fg_color="transparent")
            frame.grid_columnconfigure(0, weight=1)
            return frame

        def frame_label(frame, text):
            ctk.CTkLabel(frame, text=text,
                         font=_font(12, bold=True)).pack(
                             fill="x", anchor="w", pady=(10, 4))

        def frame_entry(frame, value, placeholder="", show=None):
            widget = ctk.CTkEntry(
                frame, fg_color=CARD_ALT, border_color=BORDER,
                text_color=TEXT, placeholder_text=placeholder, show=show)
            widget.pack(fill="x")
            if value:
                widget.insert(0, value)
            return widget

        def frame_hint(frame, text):
            ctk.CTkLabel(
                frame, text=text, font=_font(11), text_color=MUTED,
                wraplength=560, justify="left").pack(
                    fill="x", anchor="w", pady=(4, 0))

        # Khung Groq: chỉ hiện khi chọn nguồn Groq.
        groq_frame = source_frame()
        frame_label(groq_frame, "Khóa API Groq cá nhân")
        groq_key_entry = frame_entry(
            groq_frame, self.settings.groq_api_key,
            "Dán khóa Groq miễn phí (gsk_...)", show="•")
        frame_hint(
            groq_frame,
            "Chưa có khóa? Tạo khóa miễn phí tại "
            "console.groq.com/keys (không cần thẻ thanh toán) rồi dán "
            "vào ô trên. Khóa chỉ lưu trên máy này.")
        # Khung Cloudflare: chỉ hiện khi chọn nguồn Cloudflare.
        cloudflare_frame = source_frame()
        frame_label(cloudflare_frame, "Địa chỉ máy chủ chung Cloudflare")
        proxy_url_entry = frame_entry(
            cloudflare_frame, self.settings.proxy_url,
            "https://tro-ly-bien-ban-hop.<tên>.workers.dev")
        frame_label(cloudflare_frame,
                    "Mã truy cập chung của máy chủ Cloudflare")
        proxy_token_entry = frame_entry(
            cloudflare_frame, self.settings.proxy_token,
            "Mã do người quản trị máy chủ cấp", show="•")
        frame_hint(
            cloudflare_frame,
            "Địa chỉ + mã truy cập đã điền sẵn khi cài app, không cần "
            "khóa riêng. Chỉ sửa khi người quản trị máy chủ cấp mã mới.")
        # Khung Gemini Live: chỉ hiện khi chọn nguồn streaming thật.
        # Không có ô khóa riêng ở đây: streaming và viết lại biên bản
        # dùng chung một khóa Gemini ở mục ngay bên dưới.
        gemini_live_frame = source_frame()
        frame_label(gemini_live_frame,
                    "Gemini Transcribe Live (streaming thật)")
        frame_hint(
            gemini_live_frame,
            "Nguồn này dùng khóa Gemini dùng chung ở mục ngay dưới "
            "đây. Cùng một khóa đó cũng dùng để viết lại biên bản "
            "bằng Gemini, không cần nhập hai lần.")
        source_frames = {"groq": groq_frame,
                         "cloudflare": cloudflare_frame,
                         "gemini_live": gemini_live_frame}
        refresh_source_hint()
        # Một khóa Gemini duy nhất, luôn hiện để dùng cho cả streaming
        # chép lời lẫn viết lại biên bản; chọn Cloudflare/Groq thì đây
        # là mục tùy chọn cho phần viết lại bằng Gemini.
        gemini_shared_frame = source_frame()
        gemini_shared_frame.grid(row=19, column=0, sticky="ew")
        frame_label(gemini_shared_frame, "Khóa API Gemini dùng chung")
        gemini_key_entry = frame_entry(
            gemini_shared_frame, self.settings.gemini_api_key,
            "Dán khóa API Gemini miễn phí", show="•")
        frame_hint(
            gemini_shared_frame,
            "Một khóa duy nhất dùng cho cả Gemini Transcribe Live "
            "(streaming chép lời) và Gemini viết lại biên bản. Chưa "
            "có khóa? Tạo miễn phí tại aistudio.google.com/apikey. "
            "Khóa chỉ lưu trên máy này; dữ liệu gói miễn phí có thể "
            "được Google dùng để cải thiện sản phẩm.")
        frame_label(gemini_shared_frame,
                    "Mô hình Gemini viết lại biên bản")
        model_mode_labels = {
            "auto": "Tự động (khuyên dùng): chọn mô hình Flash "
                    "miễn phí tốt nhất",
            "manual": "Tự nhập tên mô hình",
        }
        model_mode_var = ctk.StringVar(
            value=model_mode_labels[
                "auto" if gemini_models.is_auto(
                    self.settings.gemini_model) else "manual"])
        model_entry = frame_entry(
            gemini_shared_frame,
            "" if gemini_models.is_auto(self.settings.gemini_model)
            else self.settings.gemini_model,
            "Ví dụ: gemini-2.5-flash")
        model_resolved_label = ctk.CTkLabel(
            gemini_shared_frame,
            text=gemini_models.resolved_label(self.settings),
            font=_font(11), text_color=MUTED,
            wraplength=560, justify="left")

        def refresh_model_mode(_value=None) -> None:
            auto = model_mode_var.get() == model_mode_labels["auto"]
            model_entry.configure(
                state="disabled" if auto else "normal")
            model_resolved_label.configure(
                text=(gemini_models.resolved_label(self.settings)
                      if auto else
                      "Đang dùng: "
                      + (model_entry.get().strip()
                         or "chưa nhập tên mô hình")
                      + " (tự nhập)"))

        ctk.CTkOptionMenu(
            gemini_shared_frame, fg_color=BTN_SOFT,
            button_color=ACCENT, button_hover_color=ACCENT_HOVER,
            text_color=TEXT, dropdown_fg_color=CARD,
            dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
            values=list(model_mode_labels.values()),
            variable=model_mode_var, font=_font(12),
            command=refresh_model_mode,
        ).pack(fill="x", before=model_entry)
        model_resolved_label.pack(fill="x", anchor="w", pady=(4, 0))
        frame_hint(
            gemini_shared_frame,
            "Tự động: app hỏi danh sách mô hình khóa của bạn dùng "
            "được, chọn mô hình Flash miễn phí mới/tốt nhất; mô "
            "hình đó lỗi hoặc hết hạn mức thì tự lùi mô hình kế "
            "tiếp, không phải sửa tay khi Google đổi tên mô hình.")
        refresh_model_mode()
        label(24, "Chép lời khi ghi âm")
        stt_labels = {
            "auto": "Tự động: online miễn phí khi có Wi-Fi, lỗi tự về offline",
            "offline": "Luôn offline trên máy (riêng tư nhất)",
            "online": "Ưu tiên online miễn phí (vẫn tự về offline khi lỗi)",
        }
        stt_var = ctk.StringVar(
            value=stt_labels.get(self.settings.stt_mode, stt_labels["auto"]))
        ctk.CTkOptionMenu(body, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=list(stt_labels.values()),
            variable=stt_var, font=_font(12),
        ).grid(row=25, column=0, sticky="ew")
        groq_buttons = ctk.CTkFrame(body, fg_color="transparent")
        groq_buttons.grid(row=26, column=0, sticky="ew", pady=(8, 2))
        ctk.CTkButton(
            groq_buttons, text="Kiểm tra kết nối online", width=180,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=lambda: self._check_groq(
                selected_source(), groq_key_entry.get(),
                proxy_url_entry.get(), proxy_token_entry.get(),
                gemini_key_entry.get()),
        ).pack(side="left")
        self.groq_status_label = ctk.CTkLabel(
            body,
            text=online_ai.usage_summary(
                online_ai.online_source_of(self.settings)),
            font=_font(11),
            text_color=MUTED,
            wraplength=560, justify="left",
        )
        self.groq_status_label.grid(row=27, column=0, sticky="w")

        final_var = ctk.BooleanVar(
            value=self.settings.auto_final_transcribe)
        ctk.CTkSwitch(
            body,
            text="Tự chép lại chính xác cuối buổi (beam 5) sau khi dừng ghi",
            variable=final_var, font=_font(12, bold=True),
        ).grid(row=34, column=0, sticky="w", pady=(16, 4))
        ctk.CTkLabel(
            body,
            text="Khuyên bật trên máy yếu: lúc họp app chép nhanh để xem "
                 "trực tiếp, dừng ghi xong app chép lại toàn bộ bản ghi "
                 "ở độ chính xác cao nhất rồi mới thay bản chữ (giữ tên "
                 "người nói). Hủy giữa chừng không mất bản trực tiếp.",
            font=_font(11), text_color=MUTED,
            wraplength=560, justify="left",
        ).grid(row=35, column=0, sticky="w")
        diar_var = ctk.BooleanVar(value=self.settings.auto_diarization)
        ctk.CTkSwitch(
            body,
            text="Tự nhận diện người phát biểu (mỗi người một màu)",
            variable=diar_var, font=_font(12, bold=True),
        ).grid(row=36, column=0, sticky="w", pady=(16, 4))
        ctk.CTkLabel(
            body,
            text="App tự tách giọng từng người ngay trên máy (không gửi "
                 "đi đâu): người mới được gán nhãn Người nói 1, 2... kèm "
                 "màu riêng cho sóng âm và dòng chép lời. Bấm thẻ tên "
                 "thành phần khi người đó nói để app học tên. Tắt mục "
                 "này nếu muốn chọn người nói thủ công như trước.",
            font=_font(11), text_color=MUTED,
            wraplength=560, justify="left",
        ).grid(row=37, column=0, sticky="w")
        update_var = ctk.BooleanVar(value=self.settings.auto_check_update)
        ctk.CTkSwitch(
            body, text="Tự kiểm tra bản cập nhật khi mở app",
            variable=update_var, font=_font(12),
        ).grid(row=38, column=0, sticky="w", pady=(16, 4))
        ctk.CTkLabel(
            body, text=f"{APP_NAME}\n{COPYRIGHT_LINE}\n{AUTHOR_LINE}",
            font=_font(11), text_color=MUTED,
            justify="left",
        ).grid(row=39, column=0, sticky="w", pady=(18, 4))

        def save() -> None:
            self.settings.organization = org_entry.get().strip()
            self.settings.place = place_entry.get().strip() or "TP. Hồ Chí Minh"
            self.settings.default_chair = chair_entry.get().strip()
            self.settings.default_secretary = secretary_entry.get().strip()
            self.settings.glossary = glossary_box.get("1.0", "end").strip()
            self.settings.ai_provider = next(
                (key for key, value in provider_labels.items()
                 if value == provider_var.get()), "auto")
            self.settings.online_enabled = bool(online_var.get())
            # Nguồn API đang chọn; thông tin của các nguồn đều được
            # lưu lại, chuyển qua lại không mất khóa/mã đã nhập.
            self.settings.online_source = selected_source()
            self.settings.use_personal_api = (
                self.settings.online_source == "groq")
            self.settings.groq_api_key = groq_key_entry.get().strip()
            self.settings.proxy_url = proxy_url_entry.get().strip()
            self.settings.proxy_token = proxy_token_entry.get().strip()
            self.settings.stt_mode = next(
                (key for key, value in stt_labels.items()
                 if value == stt_var.get()), "auto")
            # Một khóa Gemini dùng chung; có khóa là Gemini sẵn sàng
            # cho cả streaming lẫn viết lại, không cần công tắc riêng.
            self.settings.gemini_api_key = gemini_key_entry.get().strip()
            self.settings.ai_enabled = bool(self.settings.gemini_api_key)
            self.settings.gemini_model = (
                "auto" if model_mode_var.get()
                == model_mode_labels["auto"]
                else model_entry.get().strip() or "auto")
            self.settings.auto_final_transcribe = bool(final_var.get())
            self.settings.auto_diarization = bool(diar_var.get())
            self.settings.auto_check_update = bool(update_var.get())
            save_settings(self.settings)
            dialog.destroy()
            # Đang ghi âm mà đổi nguồn API thì áp dụng ngay.
            self.transcriber.update_online_config(self._online_config())
            self._gemini_fallback = False
            self._sync_gemini_streamer()
            self._refresh_mode_badge()
            self.refresh_minutes_panels(force=True)
            self.set_status(
                "Đã lưu cài đặt. Nguồn API online: "
                + online_ai.online_source_label(self.settings))

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(buttons, text="Lưu cài đặt", command=save).pack(side="right")
        ctk.CTkButton(
            buttons, text="Hủy", fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=dialog.destroy,
        ).pack(side="right", padx=(0, 8))

    # ------------------------------------------------------------------
    # Cập nhật tự động
    # ------------------------------------------------------------------
    def check_updates(self, manual: bool) -> None:
        self.update_button.configure(state="disabled")
        if manual:
            self.set_status("Đang kiểm tra bản cập nhật...")

        def worker() -> None:
            try:
                release = updater.fetch_latest_release()
                self.events.put(("update_checked", (release, manual, None)))
            except Exception as exc:
                self.events.put(("update_checked", (None, manual, str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_update_checked(self, release, manual, error) -> None:
        self.update_button.configure(state="normal")
        if error:
            self.set_status("Không kiểm tra được bản cập nhật")
            if manual:
                messagebox.showerror(
                    "Không thể kiểm tra cập nhật",
                    f"Không lấy được thông tin phiên bản từ GitHub.\n{error}")
            return
        current = updater.parse_version(APP_VERSION) or (0, 0, 0)
        if release.version > current:
            self.set_status(f"Có phiên bản mới v{release.label}")
            if messagebox.askyesno(
                    "Có phiên bản mới",
                    f"Đã có phiên bản v{release.label} "
                    f"(hiện tại v{APP_VERSION}).\n\n"
                    "Tải và cài đặt tự động? Dữ liệu cuộc họp được giữ nguyên."):
                self._download_update(release)
        else:
            self.set_status(f"Đang dùng phiên bản mới nhất v{APP_VERSION}")
            if manual:
                messagebox.showinfo(
                    "Đã cập nhật",
                    f"Bạn đang dùng phiên bản mới nhất (v{APP_VERSION}).")

    def _download_update(self, release) -> None:
        self.update_button.configure(state="disabled")
        self.set_status("Đang tải bản cập nhật...")

        def worker() -> None:
            try:
                path = updater.download_installer(
                    release,
                    on_progress=lambda ratio: self.events.put(
                        ("status", f"Đang tải bản cập nhật... {ratio * 100:.0f}%")),
                )
                self.events.put(("update_downloaded", path))
            except Exception as exc:
                self.events.put(("update_failed", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Vòng lặp giao diện
    # ------------------------------------------------------------------
    def _poll(self) -> None:
        for level, peak in self.level_meter.drain():
            self.current_level = level
            self.current_peak = peak
        if self.recorder.recording and not self.recorder.paused:
            self.levels.append((self.current_level, self._wave_color))
            self.timer_label.configure(
                text=format_clock(self.recorder.elapsed))
            if self.current_peak > 0.98:
                self.level_warning.configure(
                    text="⚠ Âm quá lớn, dễ rè - đưa micro ra xa hơn")
            elif self.current_level < 0.008:
                self.level_warning.configure(
                    text="⚠ Âm rất nhỏ - kiểm tra micro / nói gần hơn")
            else:
                self.level_warning.configure(text="")
            pending = self.transcriber.pending
            if pending and self.settings.online_enabled and \
                    getattr(self, "_online_light", "") != "sending":
                self._set_online_light("sending")
            elif not pending and \
                    getattr(self, "_online_light", "") == "sending":
                self._set_online_light("ok")
            if pending:
                _p, oldest_wait = self.transcriber.queue_status()
                wait_text = (f", câu cũ nhất đã chờ {oldest_wait:.0f} giây"
                             if oldest_wait >= 5 else "")
                diagnostic = self.transcriber.online_diagnostic()
                if diagnostic:
                    hint = f" — {diagnostic}"
                elif pending >= 6 and not self.settings.online_enabled:
                    hint = (" — bật AI online hoặc chuyển chất lượng "
                            "Cân bằng để chữ kịp tốc độ họp")
                else:
                    hint = ""
                self.live_status.configure(
                    text=f"Đang chuyển {pending} câu{wait_text}{hint}...")
            else:
                self.live_status.configure(
                    text="Đang nghe - chữ và biên bản hiện trực tiếp")
        else:
            self.levels.append((0.0, self._wave_color))
        self._draw_waveform()

        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            self._handle_event(kind, payload)
        self._maybe_finalize()
        self._maybe_auto_rewrite()
        self.root.after(120, self._poll)

    def _handle_event(self, kind: str, payload) -> None:
        if kind == "speaker_detected":
            self.current_speaker = payload.label
            self._wave_color = payload.color
            self._rebuild_speaker_chips()
            if self.recorder.recording and not self.recorder.paused:
                self.record_status.configure(
                    text=f"Đang ghi âm · {payload.label}",
                    text_color=payload.color)
        elif kind == "segment":
            self._insert_segment(payload)
        elif kind == "gemini_partial":
            text, _start = payload
            self._set_partial_text(text)
            self._set_online_light("sending")
        elif kind == "gemini_final":
            text, start, end = payload
            self._set_partial_text("")
            self._insert_segment(Segment(
                start=start, end=max(end, start),
                speaker=self.current_speaker, text=text))
        elif kind == "gemini_status":
            self.set_status(payload)
        elif kind == "gemini_fallback":
            # Streaming chết hẳn: câu nói từ giờ đi đường dự phòng
            # từng câu; phần đã stream vẫn còn trong WAV cho lượt
            # chép lại chính xác cuối buổi.
            self._gemini_fallback = True
            self._gemini_streamer = None
            self._set_partial_text("")
            self._set_online_light("error")
            self.set_status(
                f"⚠ {payload} App đã chuyển về chép lời dự phòng "
                "từng câu, âm thanh vẫn ghi đầy đủ.")
        elif kind == "status":
            self.set_status(payload)
        elif kind == "online_self_test_failed":
            self._set_online_light("error")
            self.set_status(payload)
        elif kind == "error":
            self.set_status(payload)
            messagebox.showerror("Có lỗi xảy ra", payload)
        elif kind == "final_progress":
            self.set_status(payload)
            if self._final_dialog_label is not None:
                self._final_dialog_label.configure(text=payload)
        elif kind == "import_ready":
            meeting, stored_path, duration, original_name = payload
            self.busy_file = False
            meeting.audio_path = stored_path
            meeting.duration_sec = duration
            meeting.status = "recording"
            meeting.started_at = time.time()
            self.meeting = meeting
            self.store.save_meeting(meeting)
            self._show_meeting()
            self.refresh_library()
            self.set_status(
                f"Đã nhập “{original_name}” "
                f"({format_clock(duration)}), đang chép lời...")
            self._transcribe_file_async(meeting, stored_path, replace=False)
        elif kind == "import_error":
            self.busy_file = False
            self.record_status.configure(
                text="Sẵn sàng ghi âm", text_color=ACCENT)
            messagebox.showerror("Không nhập được file ghi âm", payload)
        elif kind == "file_done":
            meeting_id, segments, duration, replace = payload
            self.busy_file = False
            self._close_final_dialog()
            if replace and not segments:
                # Lượt chép lại không ra câu nào: giữ bản realtime.
                self.record_status.configure(
                    text="Đã hoàn tất cuộc họp", text_color=GREEN)
                self.set_status(
                    "Lượt chép lại không cho kết quả, đã giữ nguyên "
                    "bản chép trực tiếp.")
            elif meeting_id == self.meeting.id:
                kept = [s for s in self.meeting.segments if s.kind != "speech"]
                if (replace and self._auto_ai_text
                        and self.meeting.summary_override
                        == self._auto_ai_text):
                    # Chép lời đã được lượt cuối sửa: bỏ biên bản AI
                    # viết từ bản realtime, tránh lệch nội dung.
                    self.meeting.summary_override = ""
                self.meeting.segments = sorted(
                    kept + segments, key=lambda s: (s.start, s.created_at))
                self.meeting.duration_sec = duration
                self.meeting.status = "done"
                self.meeting.ended_at = time.time()
                self.store.save_meeting(self.meeting)
                self.store.replace_segments(self.meeting)
                self._show_meeting()
                self.refresh_library()
                self.set_status(
                    f"Đã chuyển xong file ghi âm: {len(segments)} câu, "
                    f"{self.meeting.word_count} từ. Hãy gán tên người nói "
                    "bằng nút sửa ở từng câu nếu cần.")
        elif kind == "file_cancelled":
            self.busy_file = False
            self._close_final_dialog()
            self.meeting.status = "done"
            self.store.save_meeting(self.meeting)
            self.record_status.configure(
                text="Đã hoàn tất cuộc họp", text_color=GREEN)
            self.set_status(
                "Đã hủy lượt chép lại; bản chép trực tiếp được giữ nguyên.")
            self.refresh_minutes_panels(force=True)
            self.refresh_library()
        elif kind == "file_error":
            message, replace = payload
            self.busy_file = False
            self._close_final_dialog()
            if replace:
                # Lỗi ở lượt chép lại: bản realtime vẫn nguyên vẹn.
                self.meeting.status = "done"
                self.store.save_meeting(self.meeting)
                self.record_status.configure(
                    text="Đã hoàn tất cuộc họp", text_color=GREEN)
                self.set_status(
                    "Lượt chép lại bị lỗi, đã giữ nguyên bản chép trực tiếp.")
            else:
                self.meeting.status = "interrupted"
                self.store.save_meeting(self.meeting)
                self.record_status.configure(
                    text="Chuyển file thất bại", text_color=RECORD_RED)
            messagebox.showerror("Không chuyển được file ghi âm", message)
        elif kind == "ai_progress":
            self._set_online_light("sending")
            done, total, message = payload
            if self.ai_progress_bar is not None and total:
                self.ai_progress_bar.set(done / total)
            if self.ai_progress_label is not None:
                self.ai_progress_label.configure(text=message)
            self.set_status(message)
        elif kind == "gemini_model_resolved":
            if payload and payload != self.settings.gemini_model_resolved:
                self.settings.gemini_model_resolved = payload
                save_settings(self.settings)
        elif kind == "ai_done":
            self._set_online_light("ok")
            self._close_ai_progress()
            self.meeting.summary_override = payload
            self._auto_ai.manual_lock = False
            self._auto_ai_text = ""
            self.auto_minutes_var.set(False)
            self.store.save_meeting(self.meeting)
            self.refresh_minutes_panels(force=True)
            self.tabs.set("Biên bản trực tiếp")
            self.set_status(
                "AI đã viết lại biên bản. Hãy rà soát số liệu trước khi xuất Word.")
        elif kind == "auto_ai_done":
            meeting_id, text = payload
            self.ai_running = False
            self._auto_ai.mark_success()
            self._set_online_light("ok")
            if meeting_id == self.meeting.id and text.strip():
                if self._auto_ai.manual_lock or self._minutes_user_edited():
                    # Người dùng sửa tay trong lúc AI chạy: giữ bản sửa.
                    self._auto_ai.manual_lock = True
                    self._set_auto_ai_status(
                        "AI đã viết xong nhưng bạn đang sửa tay nên "
                        "không ghi đè bản của bạn.")
                else:
                    self._auto_ai_text = text
                    self._auto_ai_meeting_id = meeting_id
                    # Bản AI là biên bản chính thức hiện tại: lưu để
                    # xuất Word dùng đúng bản này; lượt tự động sau vẫn
                    # cập nhật tiếp khi có nội dung mới.
                    self.meeting.summary_override = text
                    self.store.save_meeting(self.meeting)
                    self._set_minutes_text(text)
                    model_note = (
                        f" ({self.settings.gemini_model_resolved})"
                        if self._rewrite_via_gemini()
                        and self.settings.gemini_model_resolved else "")
                    self._set_auto_ai_status(
                        "Đã cập nhật biên bản bằng AI" + model_note
                        + " lúc " + datetime.now().strftime("%H:%M")
                        + "; nội dung mới sẽ tự viết lại tiếp.")
        elif kind == "auto_ai_error":
            self.ai_running = False
            wait = self._auto_ai.mark_failure(time.time())
            self._set_online_light("error")
            # Giữ nguyên biên bản hiện tại (AI gần nhất hoặc theo luật),
            # chờ backoff rồi mới thử lại, không báo lỗi dồn dập.
            self._set_auto_ai_status(
                "AI online chưa viết lại được (mạng/hạn mức): giữ biên "
                f"bản hiện tại, tự thử lại sau khoảng {int(wait)} giây.")
        elif kind == "ai_cancelled":
            self._close_ai_progress()
            self.set_status("Đã hủy viết lại biên bản bằng AI.")
        elif kind == "ai_error":
            self._close_ai_progress()
            self.set_status(payload)
            messagebox.showerror("Không viết lại được biên bản", payload)
        elif kind == "groq_status":
            self.set_status(payload)
            if payload.startswith("Kết nối") and "thành công" in payload:
                self._set_online_light("ok")
            elif payload.startswith("Đang kiểm tra"):
                self._set_online_light("checking")
            elif ("chưa được" in payload or "không hợp lệ" in payload
                  or "không khớp" in payload):
                self._set_online_light("error")
            if self.groq_status_label is not None:
                try:
                    self.groq_status_label.configure(text=payload)
                except Exception:
                    self.groq_status_label = None
        elif kind == "shared_busy":
            self.set_status(
                "⚠ API dùng chung đang có người sử dụng - hãy đăng ký "
                "khóa Groq cá nhân miễn phí.")
            self._show_shared_busy_dialog()
        elif kind == "update_checked":
            self._handle_update_checked(*payload)
        elif kind == "update_downloaded":
            self.set_status("Đang khởi động trình cài đặt cập nhật...")
            try:
                updater.launch_installer(payload)
            except Exception as exc:
                self.update_button.configure(state="normal")
                messagebox.showerror("Không cài được cập nhật", str(exc))
                return
            self.root.after(600, self.root.destroy)
        elif kind == "update_failed":
            self.update_button.configure(state="normal")
            messagebox.showerror("Không tải được cập nhật", payload)

    def _draw_waveform(self) -> None:
        canvas = self.waveform
        width = max(canvas.winfo_width(), 2)
        height = max(canvas.winfo_height(), 2)
        canvas.delete("all")
        center = height / 2
        canvas.create_line(10, center, width - 10, center,
                           fill="#3A4470" if ctk.get_appearance_mode() == "Dark" else "#C9BFF5")
        count = len(self.levels)
        slot = (width - 24) / count
        bar_width = max(2, min(5, slot * 0.55))
        for index, (level, speaker_color) in enumerate(self.levels):
            x = 12 + index * slot + slot / 2
            amplitude = min(center - 6, max(2, level * height * 3.4))
            # Cùng một người phát biểu = cùng một màu sóng; khoảng lặng
            # dùng màu nhạt, âm quá lớn vẫn báo đỏ để tránh rè.
            color = (RECORD_RED if level > 0.45
                     else speaker_color if level > 0.02 else "#B9A8F2")
            canvas.create_line(
                x, center - amplitude, x, center + amplitude,
                fill=color, width=bar_width, capstyle=tk.ROUND)

    def _bind_shortcuts(self) -> None:
        self.root.bind_all("<Control-r>", lambda _e: self.toggle_recording())
        self.root.bind_all("<Control-p>", lambda _e: self.toggle_pause())
        self.root.bind_all("<Control-m>", lambda _e: self.add_bookmark())
        self.root.bind_all(
            "<Control-s>", lambda _e: (self.sync_form(),
                                       self.set_status("Đã lưu cuộc họp")))
        self.root.bind_all("<Control-e>", lambda _e: self.export("docx"))
        self.root.bind_all("<KeyPress>", self._on_key_press)

    def _on_key_press(self, event) -> None:
        if not self.recorder.recording:
            return
        focus = self.root.focus_get()
        if focus is not None and focus.winfo_class() in (
                "Entry", "Text", "TEntry", "TCombobox"):
            return
        if event.char and event.char.isdigit():
            index = int(event.char) - 1
            names = self.meeting.participants + ["Chưa xác định"]
            if 0 <= index < len(names):
                self.set_speaker(names[index])

    def _on_close(self) -> None:
        if self.recorder.recording:
            if not messagebox.askyesno(
                    "Đang ghi âm",
                    "Cuộc họp đang ghi âm. Dừng ghi, lưu lại và thoát?"):
                return
            self.stop_recording()
        self.sync_form()
        self.player.stop()
        self.root.destroy()


def main() -> None:
    root = ctk.CTk()
    MeetingApp(root)
    root.mainloop()
