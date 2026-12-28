"""Giao diện Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi (CustomTkinter).

Bố cục 3 cột phục vụ đúng luồng họp thật:
- Trái: thư viện cuộc họp + thông tin biên bản (thành phần, chương trình).
- Giữa: ghi âm, sóng âm, người đang nói và transcript hiện trực tiếp.
- Phải: biên bản trực tiếp tự cập nhật song song (quyết định, việc cần
  làm, tóm tắt, thống kê) ngay trong lúc cuộc họp đang diễn ra.
"""
from __future__ import annotations

import copy
import gc
import os
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from types import SimpleNamespace
from tkinter import filedialog, messagebox

import customtkinter as ctk

from . import (ai_summary, exporter, finalize, gemini_live,
               gemini_models, online_ai, updater)
from .auto_rewrite import AutoRewriteState, should_auto_rewrite
from .audio import (
    AudioImportError,
    LevelMeter,
    Player,
    Recorder,
    Utterance,
    import_filetypes,
    list_input_devices,
    normalize_to_wav,
)
from .diarization import OnlineDiarizer
from .display import (
    UI_SCALE_PRESETS,
    clamp_user_ui_scale,
    column_min_widths,
    compute_ui_layout,
    compute_ui_scale,
    font_design_size,
    is_compact,
    responsive_metrics,
    scaled_dialog_size,
    tk_font_size,
)
from .library_selection import delete_plan, prune_selection, toggle_selection
from .source_router import SourceRouter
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
from .ui_helpers import (
    VIETNAMESE_FONT_FAMILY,
    AccordionState,
    convert_vietnamese_typing,
    is_text_input_class,
    normalize_vietnamese_text,
)
from .ui_stability import (
    FrameTimeTracker,
    LayoutUpdateCounter,
    LevelWarningState,
    RateLimiter,
    TextGate,
    changed_bar_indexes,
    diff_span,
    is_at_bottom,
    tail_text,
    waveform_bars,
)

try:
    from app_version import APP_VERSION
except Exception:  # chạy thử ngoài thư mục gốc repo
    APP_VERSION = "1.0.0"

# Bảng màu hiện đại kiểu app ghi âm: nền navy/tím sâu, điểm nhấn tím
# violet + teal, đỏ ghi âm ấm. Mọi màu là cặp (giao diện sáng, tối) để
# CustomTkinter tự đổi theo chế độ; chữ luôn đủ tương phản để đọc rõ.
BG = ("#E9EDF8", "#070B18")            # nền cửa sổ
CARD = ("#FFFFFF", "#121A30")          # thẻ chính
CARD_ALT = ("#F2F5FE", "#1A2342")      # bề mặt phụ / ô nhập
BORDER = ("#D3DBF3", "#2B3763")        # viền thẻ
TEXT = ("#161E38", "#EDF0FF")          # chữ chính
MUTED = ("#55607E", "#A7B0CC")         # chữ phụ
BTN_SOFT = ("#E4E8F7", "#232C4E")      # nút phụ
BTN_HOVER = ("#D3DAF2", "#2C3763")     # nút phụ khi rê chuột
ACCENT = ("#4F46E5", "#818CF8")        # tím violet chủ đạo
ACCENT_HOVER = ("#4338CA", "#6366F1")
ACCENT_SOFT = ("#E7E1FF", "#2A2150")   # nền nhấn nhạt (huy hiệu, sóng âm)
TEAL = ("#0F766E", "#2DD4BF")          # điểm nhấn phụ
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
    # Chữ lớn hơn 2 size trên mọi màn hình (yêu cầu của Nguyễn):
    # cộng tập trung tại đây nên mọi nhãn/nút/biên bản đều to lên,
    # CustomTkinter tự nhân tiếp tỷ lệ màn hình + hệ số người dùng.
    return ctk.CTkFont(family=VIETNAMESE_FONT_FAMILY,
                       size=font_design_size(size),
                       weight="bold" if bold else "normal")


def _prepare_vietnamese_entry(entry, size=12):
    """Ô nhập gõ tiếng Việt (Unikey/EVKey Telex/VNI) không bị chặn.

    Đặt font Segoe UI tường minh (đủ dấu dựng sẵn + tổ hợp) và
    không gắn validate/lọc phím nào: bộ gõ cần nhận trọn chuỗi
    phím rồi tự ghép dấu, lọc ký tự ở đây là mất dấu. Chuẩn hóa
    NFC chỉ làm khi đọc giá trị ra (sync_form/add_*), không can
    thiệp trong lúc đang gõ/dán.
    """
    try:
        entry.configure(font=_font(size))
    except Exception:
        pass
    return entry


class VietnameseEntry(tk.Entry):
    """Ô nhập Tk GỐC cho thông tin biên bản, gõ VNI/Telex ra dấu.

    CustomTkinter Entry là canvas bọc quanh Entry ẩn; trên máy
    Nguyễn bộ gõ VNI không ghép được dấu trong đó ("Phong2 hop5"
    giữ nguyên chữ số). Tk Entry gốc nhận trọn phím/IME của
    Windows như Notepad. Thêm lớp dự phòng trong app: phím dấu VNI
    (1-9) và Telex chắc chắn được chuyển ngay khi gõ
    (Phong2 -> Phòng) kể cả khi bộ gõ đang tắt, giữ nguyên con
    trỏ; bộ gõ đã ghép dấu sẵn thì không chuyển hai lần.
    Placeholder tự vẽ bằng chữ mờ, get() trả "" khi đang hiện
    placeholder để sync_form không lưu chữ gợi ý thành dữ liệu.
    """

    def __init__(self, parent, placeholder="", font=None, bg="#F4F6FD",
                 fg="#161E38", border="#D9DFF2",
                 placeholder_fg="#55607E", accent="#5B3DF0", **kwargs):
        self._placeholder = placeholder or ""
        self._placeholder_showing = False
        self._colors = {
            "bg": bg, "fg": fg, "border": border,
            "placeholder_fg": placeholder_fg, "accent": accent,
        }
        super().__init__(
            parent, font=font or (VIETNAMESE_FONT_FAMILY, 12),
            bg=bg, fg=fg, insertbackground=fg,
            selectbackground=accent, selectforeground="white",
            relief="flat", bd=0, highlightthickness=1,
            highlightbackground=border, highlightcolor=accent,
            width=10, **kwargs)
        # bind() luôn cộng thêm handler (add="+"): mã ngoài gắn
        # <FocusOut>/<KeyRelease> không được ghi đè handler
        # placeholder/chuyển dấu gắn ở đây.
        super().bind("<FocusIn>", self._on_focus_in, add="+")
        super().bind("<FocusOut>", self._on_focus_out, add="+")
        super().bind("<KeyRelease>", self._on_key_release, add="+")
        self._show_placeholder()

    # -- placeholder -------------------------------------------------
    def _show_placeholder(self):
        if self._placeholder and not super().get():
            self._placeholder_showing = True
            super().delete(0, "end")
            super().insert(0, self._placeholder)
            super().configure(fg=self._colors["placeholder_fg"])
            self.icursor(0)

    def _hide_placeholder(self):
        if self._placeholder_showing:
            self._placeholder_showing = False
            super().delete(0, "end")
            super().configure(fg=self._colors["fg"])

    def _on_focus_in(self, _event=None):
        self._hide_placeholder()

    def _on_focus_out(self, _event=None):
        self._show_placeholder()

    def get(self):
        if self._placeholder_showing:
            return ""
        return super().get()

    def insert(self, index, string):
        if self._placeholder_showing:
            self._hide_placeholder()
        return super().insert(index, string)

    def delete(self, first, last=None):
        if self._placeholder_showing:
            # Xóa khi đang hiện placeholder = vẫn trống; hiện lại
            # placeholder nếu không đang focus (sync_form/_show_meeting
            # gọi delete rồi insert giá trị thật ngay sau).
            self._placeholder_showing = False
            super().delete(0, "end")
            super().configure(fg=self._colors["fg"])
            if self.focus_get() is not self:
                self._show_placeholder()
            return None
        result = super().delete(first, last)
        if not super().get() and self.focus_get() is not self:
            self._show_placeholder()
        return result

    # -- gắn handler/đặt vị trí: giữ chiều cao như CTkEntry cũ -----
    def bind(self, sequence=None, func=None, add=None):
        return super().bind(sequence, func, add="+")

    def grid(self, **kwargs):
        kwargs.setdefault("ipady", 5)
        return super().grid(**kwargs)

    def pack(self, **kwargs):
        kwargs.setdefault("ipady", 5)
        return super().pack(**kwargs)

    def set_colors(self, bg, fg, border, placeholder_fg, accent):
        self._colors = {
            "bg": bg, "fg": fg, "border": border,
            "placeholder_fg": placeholder_fg, "accent": accent,
        }
        super().configure(
            bg=bg, insertbackground=fg, selectbackground=accent,
            highlightbackground=border, highlightcolor=accent,
            fg=placeholder_fg if self._placeholder_showing else fg)

    # -- chuyển VNI/Telex dự phòng -----------------------------------
    def _on_key_release(self, event):
        if self._placeholder_showing:
            return
        # Ctrl/Alt + phím là phím tắt, không phải bỏ dấu.
        if int(getattr(event, "state", 0) or 0) & 0xC:  # Ctrl/Alt; không chặn NumLock/CapsLock
            return
        char = getattr(event, "char", "") or ""
        if len(char) != 1 or not char.isalnum():
            return
        try:
            if self.selection_present():
                return
            cursor = self.index(tk.INSERT)
        except Exception:
            return
        text = super().get()
        new_text, new_cursor = convert_vietnamese_typing(text, cursor)
        if new_text == text:
            return
        super().delete(0, "end")
        super().insert(0, new_text)
        self.icursor(new_cursor)


_MIC_IMAGES = {}


def _mic_image(state="idle", size=34):
    """Ảnh micro vàng VIP vẽ sẵn (không dùng emoji dễ thành ô vuông)."""
    key = (state, size)
    if key not in _MIC_IMAGES:
        try:
            from .icon_art import draw_mic
            image = draw_mic(256, state)
            _MIC_IMAGES[key] = ctk.CTkImage(
                light_image=image, dark_image=image, size=(size, size))
        except Exception:
            _MIC_IMAGES[key] = None
    return _MIC_IMAGES[key]


def _bind_wraplength(container, label, pad=24, minimum=120,
                     freeze=None, registry=None):
    """Chữ tự xuống dòng theo bề ngang thật của khung chứa.

    wraplength cố định gây tràn chữ trên màn hình 13.3 inch, nhưng
    đổi wraplength liên tục cũng là nguồn giật: mỗi lần đổi là một
    lần tính lại bố cục, và trên Windows thanh cuộn hiện/ẩn làm bề
    ngang khung dao động vài pixel, nhãn xuống dòng lại, khung đổi
    cao, thanh cuộn lại đổi — vòng lặp chạy qua chạy lại. Vì vậy:
    bỏ qua thay đổi dưới 16px, gộp sự kiện 500ms, và ĐÓNG BĂNG hẳn
    trong lúc ghi âm (freeze) — chỉ áp dụng bề ngang mới khi cửa sổ
    đã dừng kéo và không còn ghi âm, qua registry để vòng poll xả.
    """
    state = {"pending": None, "after": None}

    def _flush(force=False):
        state["after"] = None
        width = state["pending"]
        if width is None:
            return
        if freeze is not None and freeze() and not force:
            return  # giữ pending, xả sau khi dừng ghi âm
        state["pending"] = None
        try:
            current = int(label.cget("wraplength") or 0)
            if abs(current - width) >= 16:
                label.configure(wraplength=width)
        except Exception:
            pass

    def _apply(event):
        width = max(int(event.width) - pad, minimum)
        try:
            current = int(label.cget("wraplength") or 0)
        except Exception:
            return
        if abs(current - width) < 16:
            return
        state["pending"] = width
        if freeze is not None and freeze():
            return
        if state["after"] is None:
            try:
                state["after"] = label.after(500, _flush)
            except Exception:
                state["after"] = None
    container.bind("<Configure>", _apply, add="+")
    if registry is not None:
        registry.append(_flush)
    return _flush


class MeetingApp:
    def __init__(self, root: ctk.CTk) -> None:
        self.root = root
        self.settings: Settings = load_settings()
        ctk.set_appearance_mode(self.settings.theme)
        ctk.set_default_color_theme("blue")
        self.root.title(APP_NAME)
        self._set_window_icon()
        # Mở app ở giữa màn hình với cửa sổ mục tiêu 75% x 78% màn
        # hình (tối thiểu 1024x600 để 3 cột còn dùng được), không
        # phóng to tối đa. Tỷ lệ giao diện suy ra từ kích thước cửa
        # sổ và phải đặt trước khi dựng widget; khi người dùng tự
        # phóng to/thu nhỏ cửa sổ, _on_root_configure sẽ chỉnh lại
        # tỷ lệ theo kích thước mới.
        self.screen_width = self.root.winfo_screenwidth()
        self.screen_height = self.root.winfo_screenheight()
        self.user_ui_scale = clamp_user_ui_scale(self.settings.ui_scale)
        layout = compute_ui_layout(self.screen_width, self.screen_height,
                                   self.user_ui_scale)
        self.ui_scale = layout.scale
        # Màn hình 13.3 inch: nhãn ngắn + huy hiệu gọn để không
        # cắt tiêu đề/tab/nút xuất như ảnh v1.0.73.
        self.compact = is_compact(layout.width, layout.scale)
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
        # Câu VAD trong lúc streaming: đệm lại, streaming chết thì
        # phát lại qua đường dự phòng để không mất chữ đầu buổi.
        self._gemini_utterance_buffer: deque = deque(maxlen=30)
        self._gemini_sliced_fallback: list = []
        self._gemini_banner = ""
        self._stopping_since = 0.0
        self._auto_exported_path = ""
        self._final_pass_active = False
        self._minutes_refresh_at = 0.0
        self._minutes_refresh_pending = False
        self._gemini_started_elapsed = 0.0
        self._gemini_streamer_key = ""
        self._gemini_probe_running = False
        # Khởi động nhanh: đệm khối âm thanh đầu buổi trong lúc
        # streamer Gemini chưa kịp tạo/kết nối, phát lại ngay khi
        # streamer sẵn sàng để không mất tiếng đầu; mốc chờ chữ đầu.
        self._pre_stream_chunks: deque = deque(maxlen=600)
        self._record_started_at = 0.0
        self._first_text_seen = True
        self.microphones: list = []
        # Bộ điều phối nguồn dùng chung cho chép lời + viết lại +
        # huy hiệu: một nguồn dính duy nhất, không nhảy qua lại.
        self._source_router = SourceRouter(
            [item["source"] for item in
             online_ai.priority_chain(self.settings)],
            preferred=getattr(
                self.settings, "online_preferred_source", ""))
        self._badge_pending_source = None
        self._badge_source_after = None
        self.transcriber = StreamingTranscriber(
            models=self.models,
            on_segment=lambda seg: self.events.put(("segment", seg)),
            on_status=lambda text: self.events.put(("status", text)),
            on_error=lambda text: self.events.put(("error", text)),
            speaker_provider=lambda: self.current_speaker,
            on_shared_busy=lambda: self.events.put(("shared_busy", None)),
            on_source=lambda src, reason: self.events.put(
                ("online_source", (src, reason))),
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
        self._finalize_cancel = None
        self._finalize_cancel_button = None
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
        self._gemini_key_dialog = None
        self.groq_status_label = None
        self._search_after = None
        # Chọn nhiều cuộc họp trong thư viện để xóa cùng lúc: tập id
        # đã tích + danh sách id đang hiện (để lọc lựa chọn cũ khi
        # tìm kiếm/xóa). Nút thanh công cụ gắn sau khi dựng cột trái.
        self._library_selected: set[str] = set()
        self._library_visible_ids: list[str] = []
        self._library_select_all_button = None
        self._library_clear_button = None
        self._library_delete_button = None
        self._segment_rows: dict[str, ctk.CTkFrame] = {}
        self._row_text_labels: dict[str, ctk.CTkLabel] = {}
        self._speaker_buttons: dict[str, ctk.CTkButton] = {}
        self._speaker_chip_names: list[str] = []
        # Chống nhấp nháy khi chép lời dài: chỉ vẽ lại khi chữ đổi,
        # gộp cập nhật dồn dập, cuộn một lần duy nhất.
        self._label_cache: dict[int, tuple] = {}
        self._partial_gate = TextGate(min_interval=0.25)
        self._partial_flush_after = None
        self._status_gate = TextGate(min_interval=1.0)
        self._live_status_gate = TextGate(min_interval=1.0)
        self._scroll_after = None
        self._wave_items: list[int] = []
        self._wave_center_item = None
        self._wave_bars_drawn: list[tuple] = []
        self._wave_size = (0, 0)
        self._wave_limiter = RateLimiter(0.16)  # ~6 khung/giây, đủ mượt mà không giật
        self._panels_signature = None
        self._panels_refresh_at = 0.0
        self._badge_rendered: tuple | None = None
        self._actual_online_source = ""
        self._online_fallback_reason = ""
        # Chống giật đợt 2 (máy thật v1.0.80 vẫn chạy qua chạy lại):
        # đóng băng xuống dòng khi ghi âm, đếm cập nhật bố cục/phút
        # ghi nhật ký chẩn đoán, cảnh báo âm lượng có trễ.
        self._wraplength_flushers: list = []
        # Ô nhập Tk gốc (thông tin biên bản/tìm kiếm/ghi chú) để
        # đổi màu theo giao diện sáng/tối và cỡ chữ theo tỷ lệ.
        self._vietnamese_entries: list = []
        self._layout_counter = LayoutUpdateCounter(window=60.0)
        self._level_warning_state = LevelWarningState()
        self._frozen_wrap_width: int | None = None
        self._batching_events = False
        # Việc nặng rời luồng giao diện: lưu SQLite + dựng biên bản
        # theo luật chạy luồng nền; hàng chép lời ảo hóa tối đa
        # ~80 hàng hiện, câu cũ gập sau nút "Xem thêm".
        self._save_queue: queue.Queue = queue.Queue()
        self._save_thread = threading.Thread(
            target=self._save_worker, daemon=True, name="autosave")
        self._save_thread.start()
        self._minutes_render_running = False
        self._minutes_render_count = -1
        self._row_limit = 60
        self._hidden_segment_count = 0
        self._show_more_button = None
        self._word_count_cached = 0
        self._pending_events: list = []
        self._frame_tracker = FrameTimeTracker()

        self._build_layout()
        self.root.bind("<Configure>", self._on_root_configure)
        self._load_initial_meeting()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._bind_shortcuts()
        def _report_exc(exc_type, exc, tb):
            import traceback as _tb
            try:
                from .telemetry import report_error
                report_error(self.settings, APP_VERSION, exc_type, exc,
                             "".join(_tb.format_exception(exc_type, exc, tb)))
            except Exception:
                pass
        self.root.report_callback_exception = _report_exc
        self.root.after(250, self._poll)
        # Hộp nhắc nhập khóa Gemini riêng: chỉ hiện một lần khi
        # chưa có khóa; bấm "Để sau" là không nhắc lại nữa.
        self.root.after(1200, self._maybe_show_gemini_key_prompt)
        if self.settings.auto_check_update:
            self.root.after(1800, lambda: self.check_updates(manual=False))
        # Làm nóng nền ngay khi mở app: hàng đợi chép lời, mô hình
        # dự phòng nhẹ, kiểm tra chuỗi online và bắt tay thử Gemini
        # (nhớ mô hình dùng được). Bấm ghi âm ngay không phải chờ.
        self.root.after(250, self._prewarm_background)

    def _apply_column_min_widths(self) -> None:
        """Co bề ngang tối thiểu của 3 cột theo tỷ lệ giao diện."""
        if self._main_frame is None:
            return
        for column, min_width in enumerate(
                column_min_widths(self.ui_scale, self.compact)):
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
        # Không đổi tỷ lệ trong lúc đang kéo: set_widget_scaling
        # giữa chừng làm CustomTkinter vẽ lại toàn bộ và bố cục
        # vỡ (co hết mức rồi bung, chữ bị cắt khi phóng to).
        # Cột tự co giãn theo cửa sổ trong lúc kéo; thả chuột
        # 300ms mới chỉnh tỷ lệ một lần cho vừa kích thước mới.
        if self._resize_after is not None:
            self.root.after_cancel(self._resize_after)
        self._resize_after = self.root.after(
            300, self._apply_responsive_scale)

    def _apply_responsive_scale(self) -> None:
        """Đặt lại tỷ lệ giao diện theo kích thước cửa sổ hiện tại."""
        self._resize_after = None
        if self.recorder.recording:
            # Đóng băng tỷ lệ trong lúc ghi âm: set_widget_scaling
            # vẽ lại TOÀN BỘ giao diện, là cú giật lớn nhất. Áp dụng
            # ngay khi dừng ghi (kiểm tra lại mỗi giây).
            self._resize_after = self.root.after(
                1000, self._apply_responsive_scale)
            return
        width, height = self._pending_window_size
        if width < 900 or height < 500:
            return  # cửa sổ đang bị kéo quá nhỏ, giữ nguyên tỷ lệ
        scale = compute_ui_scale(width, height, self.screen_width,
                                 self.user_ui_scale)
        if abs(scale - self.ui_scale) < 0.04:
            return
        self.ui_scale = scale
        ctk.set_widget_scaling(scale)
        self._apply_column_min_widths()
        self._refresh_vietnamese_entries()
        # Hàng chép lời không gắn <Configure> riêng (tránh bão vẽ
        # lại); cửa sổ đã dừng kéo thì cập nhật bề ngang xuống dòng
        # một lượt duy nhất cho các hàng đang hiện.
        wrap = self._transcript_wrap_width()
        for label in list(self._row_text_labels.values()):
            try:
                if abs(int(label.cget("wraplength") or 0) - wrap) >= 8:
                    label.configure(wraplength=wrap)
            except Exception:
                pass

    def _apply_user_ui_scale(self, value) -> None:
        """Áp dụng cỡ giao diện người dùng chọn, ngay không cần restart.

        Đang ghi âm thì hoãn tới khi dừng ghi (set_widget_scaling vẽ
        lại toàn bộ giao diện là cú giật lớn nhất khi họp dài); vòng
        _apply_responsive_scale sẽ tự áp dụng lúc đó vì hệ số mới đã
        được ghi vào self.user_ui_scale.
        """
        self.user_ui_scale = clamp_user_ui_scale(value)
        if self.recorder.recording:
            if self._resize_after is not None:
                self.root.after_cancel(self._resize_after)
            self._resize_after = self.root.after(
                1000, self._apply_responsive_scale)
            return
        width, height = self._pending_window_size
        scale = compute_ui_scale(width, height, self.screen_width,
                                 self.user_ui_scale)
        if scale != self.ui_scale:
            self.ui_scale = scale
            ctk.set_widget_scaling(scale)
            self._apply_column_min_widths()
            self._refresh_vietnamese_entries()
        # Hàng chép lời Tk thuần không tự đổi cỡ: dựng lại để chữ
        # theo cỡ mới (chỉ khi không ghi âm, số hàng hiện đã ảo hóa).
        if self.meeting.segments:
            self._rebuild_transcript()
        wrap = self._transcript_wrap_width()
        for label in list(self._row_text_labels.values()):
            try:
                label.configure(wraplength=wrap)
            except Exception:
                pass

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

    def _center_dialog(self, dialog, width: int, height: int) -> None:
        """Đặt hộp thoại giữa cửa sổ chính, không tràn khỏi màn hình."""
        try:
            x = self.root.winfo_rootx() + max(
                (self.root.winfo_width() - width) // 2, 0)
            y = self.root.winfo_rooty() + max(
                (self.root.winfo_height() - height) // 2, 0)
            x = min(x, max(self.screen_width - width, 0))
            y = min(y, max(self.screen_height - height, 0))
            dialog.geometry(f"{width}x{height}+{x}+{y}")
        except Exception:
            dialog.geometry(f"{width}x{height}")

    # ------------------------------------------------------------------
    # Bố cục
    # ------------------------------------------------------------------
    def _build_layout(self) -> None:
        self.root.configure(fg_color=BG)
        # Giữ chỗ thanh trạng thái (chân giao diện) TRƯỚC: hàng
        # chính co lại theo phần còn lại, không bao giờ đẩy chân
        # xuống dưới mép cửa sổ/thanh tác vụ như ảnh v1.0.81.
        self.root.grid_rowconfigure(0, weight=0)
        self.root.grid_rowconfigure(1, weight=1, minsize=0)
        self.root.grid_rowconfigure(
            2, weight=0, minsize=34 if self.compact else 44)
        self.root.grid_columnconfigure(0, weight=1)
        self._build_header()
        self._build_status_bar()

        main = ctk.CTkFrame(self.root, fg_color="transparent")
        self._main_frame = main
        _pad = 8 if self.compact else 14
        main.grid(row=1, column=0, sticky="nsew", padx=_pad,
                  pady=(2, 4) if self.compact else (4, 8))
        main.grid_rowconfigure(0, weight=1)
        main.grid_columnconfigure(0, weight=0)
        main.grid_columnconfigure(1, weight=3)
        main.grid_columnconfigure(2, weight=2)
        self._apply_column_min_widths()

        self._build_left(main)
        self._build_center(main)
        self._build_right(main)

    def _build_header(self) -> None:
        # Header lưới 2 dòng cân hai bên:
        #   dòng 1: tiêu đề app          | các nút Cập nhật/Cài đặt/Tối
        #   dòng 2: bản quyền · tác giả  | huy hiệu trạng thái online
        # Hai dòng cùng chiều cao cố định (34/24, tự co theo tỉ lệ màn
        # hình) để trái-phải thẳng hàng, không bên nào cao thấp lệch nhau.
        header = ctk.CTkFrame(self.root, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew",
                    padx=10 if self.compact else 16,
                    pady=(6, 2) if self.compact else (8, 4))
        header.grid_columnconfigure(0, weight=1)
        # Cột huy hiệu bề ngang tối thiểu cố định: chữ huy hiệu đổi
        # mỗi 5 giây (phút streaming/lượt dùng) không kéo cột tiêu
        # đề co giãn, bản quyền xuống dòng lại.
        header.grid_columnconfigure(
            1, weight=0, minsize=430 if self.compact else 700)
        title_row = ctk.CTkFrame(header, fg_color="transparent")
        title_row.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            title_row, text="", image=_mic_image(
                "idle", 26 if self.compact else 32),
            width=30 if self.compact else 38).pack(side="left")
        self._title_label = ctk.CTkLabel(
            title_row, text=APP_NAME,
            font=_font(15 if self.compact else 19, bold=True),
            text_color=TEXT, anchor="w", justify="left")
        self._title_label.pack(side="left", fill="x", expand=True)
        self._bind_wrap(header, self._title_label, pad=340)
        self._copyright_label = ctk.CTkLabel(
            header,
            text=(f"{COPYRIGHT_LINE} · {AUTHOR_LINE}"),
            font=_font(10 if self.compact else 11),
            text_color=MUTED, anchor="w", justify="left")
        self._copyright_label.grid(row=1, column=0, sticky="ew",
                                   pady=(2, 0))
        self._bind_wrap(header, self._copyright_label, pad=340)
        header_actions = ctk.CTkFrame(header, fg_color="transparent")
        header_actions.grid(row=0, column=1, sticky="e", padx=(16, 0))
        self.update_button = ctk.CTkButton(
            header_actions, text=f"Cập nhật · v{APP_VERSION}",
            width=126 if self.compact else 160,
            height=30 if self.compact else 34,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=lambda: self.check_updates(manual=True),
        )
        self.update_button.pack(side="left")
        ctk.CTkButton(
            header_actions, text="⚙ Cài đặt", width=78 if self.compact else 92,
            height=28 if self.compact else 32,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.open_settings,
        ).pack(side="left", padx=(8, 0))
        self.theme_button = ctk.CTkButton(
            header_actions,
            text="🌙 Tối" if self.settings.theme != "dark" else "☀ Sáng",
            width=68 if self.compact else 82,
            height=30 if self.compact else 34, fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=self._toggle_theme,
        )
        self.theme_button.pack(side="left", padx=(8, 0))
        self.mode_badge = ctk.CTkLabel(
            header, text="  ● XỬ LÝ CỤC BỘ  ",
            font=_font(10, bold=True), text_color=GREEN,
            fg_color=ACCENT_SOFT, corner_radius=10, anchor="e",
            justify="right",
            height=22 if self.compact else 24,
            wraplength=420 if self.compact else 690,
        )
        self.mode_badge.grid(row=1, column=1, sticky="ew",
                             padx=(10, 0), pady=(2, 0))
        self._refresh_mode_badge()

    def _build_left(self, main) -> None:
        left = ctk.CTkFrame(main, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        left.grid(row=0, column=0, sticky="nsew",
                  padx=(0, 6 if self.compact else 10))
        # Hai khung trái CỐ ĐỊNH vị trí + tỷ lệ chiều cao (thư viện
        # 2 phần, thông tin biên bản 5 phần của chiều cao còn lại):
        # tiêu đề/thanh công cụ đứng yên ngoài vùng cuộn, chỉ nội
        # dung bên trong kéo lên/xuống. Thêm cuộc họp/người/mục
        # không làm khung phình hay đẩy khung kia xô lệch; cửa sổ
        # đổi kích thước thì hai khung co giãn theo đúng tỷ lệ này.
        left.grid_rowconfigure(0, weight=0)
        left.grid_rowconfigure(1, weight=0)
        left.grid_rowconfigure(
            2, weight=2, uniform="left-panels",
            minsize=118 if self.compact else 150)
        left.grid_rowconfigure(
            3, weight=5, uniform="left-panels",
            minsize=210 if self.compact else 270)
        left.grid_columnconfigure(0, weight=1)

        actions = ctk.CTkFrame(left, fg_color="transparent")
        actions.grid(row=0, column=0, sticky="ew", padx=10,
                     pady=(8, 6) if self.compact else (12, 8))
        ctk.CTkButton(
            actions, text="＋ Cuộc họp mới", font=_font(13, bold=True),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
            command=self.new_meeting,
        ).pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkButton(
            actions, text="Nhập file ghi âm", fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=self.import_audio,
        ).pack(side="left", expand=True, fill="x")

        self.search_entry = self._vietnamese_entry(
            left, "🔎 Tìm cuộc họp, nội dung, người nói...")
        self.search_entry.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))
        self.search_entry.bind("<KeyRelease>", self._on_search_typed)

        # Khung thư viện cố định: tiêu đề + thanh công cụ đứng yên,
        # chỉ danh sách cuộc họp cuộn bên trong.
        self.library_panel = ctk.CTkFrame(
            left, fg_color="transparent")
        self.library_panel.grid(
            row=2, column=0, sticky="nsew", padx=6, pady=(0, 6))
        self.library_panel.grid_propagate(False)
        self.library_panel.grid_columnconfigure(0, weight=1)
        self.library_panel.grid_rowconfigure(0, weight=0)
        self.library_panel.grid_rowconfigure(1, weight=0)
        self.library_panel.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(
            self.library_panel, text="THƯ VIỆN CUỘC HỌP",
            font=_font(11, bold=True), text_color=MUTED).grid(
            row=0, column=0, sticky="w", padx=8)
        # Thanh công cụ chọn/xóa nhiều cuộc họp cùng lúc: tích ô
        # vuông ở từng hàng rồi bấm "Xóa đã chọn (N)".
        library_tools = ctk.CTkFrame(
            self.library_panel, fg_color="transparent")
        library_tools.grid(row=1, column=0, sticky="ew", padx=4,
                           pady=(4, 0))
        library_tools.grid_columnconfigure(0, weight=4)
        library_tools.grid_columnconfigure(1, weight=3)
        library_tools.grid_columnconfigure(2, weight=5)
        tool_font = _font(9 if self.compact else 10)
        tool_height = 28 if self.compact else 30
        self._library_select_all_button = ctk.CTkButton(
            library_tools, text="Chọn tất cả", font=tool_font,
            height=tool_height, fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=self._library_select_all)
        self._library_select_all_button.grid(
            row=0, column=0, sticky="ew", padx=(0, 4))
        self._library_clear_button = ctk.CTkButton(
            library_tools, text="Bỏ chọn", font=tool_font,
            height=tool_height, fg_color=BTN_SOFT, hover_color=BTN_HOVER,
            text_color=TEXT, command=self._library_clear_selection)
        self._library_clear_button.grid(
            row=0, column=1, sticky="ew", padx=(0, 4))
        self._library_delete_button = ctk.CTkButton(
            library_tools, text="Xóa đã chọn (0)", font=tool_font,
            height=tool_height, fg_color=RECORD_RED,
            hover_color=RECORD_HOVER, text_color="white",
            command=self.delete_selected_meetings)
        self._library_delete_button.grid(row=0, column=2, sticky="ew")
        self.library_frame = ctk.CTkScrollableFrame(
            self.library_panel, fg_color="transparent")
        self.library_frame.grid(
            row=2, column=0, sticky="nsew", padx=2, pady=(4, 2))
        self.library_frame.grid_columnconfigure(0, weight=1)
        self._stabilize_scrollbar(self.library_frame)

        # Khung thông tin biên bản cố định: tiêu đề đứng yên, toàn
        # bộ ô nhập/danh sách thành phần/chương trình cuộn bên
        # trong; thêm người/mục chỉ dài vùng cuộn, không đẩy khung.
        self.info_panel = ctk.CTkFrame(left, fg_color="transparent")
        self.info_panel.grid(
            row=3, column=0, sticky="nsew", padx=6, pady=(0, 8))
        self.info_panel.grid_propagate(False)
        self.info_panel.grid_columnconfigure(0, weight=1)
        self.info_panel.grid_rowconfigure(0, weight=0)
        self.info_panel.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            self.info_panel, text="THÔNG TIN BIÊN BẢN",
            font=_font(11, bold=True), text_color=MUTED).grid(
            row=0, column=0, sticky="w", padx=8, pady=(0, 4))
        info = ctk.CTkScrollableFrame(
            self.info_panel, fg_color="transparent")
        self.info_frame = info
        info.grid(row=1, column=0, sticky="nsew", padx=2)
        info.grid_columnconfigure(0, weight=1)
        self._stabilize_scrollbar(info)

        def field_label(row, text):
            ctk.CTkLabel(info, text=text, font=_font(11, bold=True),
                         text_color=MUTED).grid(
                row=row, column=0, sticky="w", pady=(4, 2))

        field_label(0, "Tên cuộc họp")
        self.title_entry = self._form_entry(
            info, 1, "Ví dụ: Họp giao ban tháng 12/2026")
        field_label(2, "Mẫu biên bản")
        template_labels = [TEMPLATES[k]["label"] for k in TEMPLATES]
        self.template_menu = ctk.CTkOptionMenu(info, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=template_labels, font=_font(12),
             command=self._on_template_changed)
        self.template_menu.grid(row=3, column=0, sticky="ew", pady=(0, 6))
        field_label(4, "Địa điểm họp")
        self.location_entry = self._form_entry(
            info, 5, "Ví dụ: Phòng họp Chi cục")
        field_label(6, "Chủ trì cuộc họp")
        self.chair_entry = self._form_entry(
            info, 7, "Họ tên, chức vụ người chủ trì")
        field_label(8, "Thư ký cuộc họp")
        self.secretary_entry = self._form_entry(
            info, 9, "Họ tên người ghi biên bản")

        _part_label = ctk.CTkLabel(
            info, text="Thành phần tham dự",
            font=_font(12, bold=True), anchor="w", justify="left")
        _part_label.grid(row=10, column=0, sticky="ew", pady=(6, 4))
        self._bind_wrap(info, _part_label, pad=16)
        add_row = ctk.CTkFrame(info, fg_color="transparent")
        add_row.grid(row=11, column=0, sticky="ew")
        add_row.grid_columnconfigure(0, weight=1)
        self.participant_entry = self._vietnamese_entry(
            add_row, "Ví dụ: Nguyễn Văn A - Phòng QLCN")
        self.participant_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.participant_entry.bind("<Return>", lambda _e: self.add_participant())
        ctk.CTkButton(add_row, text="Thêm", width=58,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
                      command=self.add_participant).grid(row=0, column=1)
        self.participants_frame = ctk.CTkFrame(info, fg_color="transparent")
        self.participants_frame.grid(row=12, column=0, sticky="ew", pady=(6, 0))

        _agenda_label = ctk.CTkLabel(
            info, text="Chương trình / nội dung họp",
            font=_font(12, bold=True), anchor="w", justify="left")
        _agenda_label.grid(row=13, column=0, sticky="ew", pady=(8, 4))
        self._bind_wrap(info, _agenda_label, pad=16)
        agenda_row = ctk.CTkFrame(info, fg_color="transparent")
        agenda_row.grid(row=14, column=0, sticky="ew")
        agenda_row.grid_columnconfigure(0, weight=1)
        self.agenda_entry = self._vietnamese_entry(
            agenda_row, "Ví dụ: Báo cáo tổng đàn quý IV")
        self.agenda_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.agenda_entry.bind("<Return>", lambda _e: self.add_agenda())
        ctk.CTkButton(agenda_row, text="Thêm", width=58,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
                      command=self.add_agenda).grid(row=0, column=1)
        self.agenda_frame = ctk.CTkFrame(info, fg_color="transparent")
        self.agenda_frame.grid(row=15, column=0, sticky="ew", pady=(6, 0))

    def _set_label(self, label, text: str, text_color=None) -> None:
        """Đặt chữ cho nhãn chỉ khi thật sự đổi.

        configure() cùng một nội dung vẫn kích hoạt tính lại bố cục
        và vẽ lại trên Windows; vòng poll 120ms mà đặt chữ vô điều
        kiện cho timer/cảnh báo/trạng thái là nguồn nhấp nháy chính
        khi họp dài.
        """
        key = id(label)
        value = (text, text_color)
        if self._label_cache.get(key) == value:
            return
        self._label_cache[key] = value
        self._layout_counter.record("label", time.monotonic())
        try:
            if text_color is None:
                label.configure(text=text)
            else:
                label.configure(text=text, text_color=text_color)
        except Exception:
            pass

    def _bind_wrap(self, container, label, pad=24, minimum=120):
        """Gắn xuống dòng có đóng băng trong lúc ghi âm."""
        return _bind_wraplength(
            container, label, pad=pad, minimum=minimum,
            freeze=lambda: self.recorder.recording,
            registry=self._wraplength_flushers)

    def _fixed_height(self, parent, height: int):
        """Khung chiều cao cố định: nội dung đổi không đẩy bố cục.

        Nhãn trạng thái/chữ tạm đổi số dòng theo nội dung là nguồn
        giật chính: khung chép lời co/giãn mỗi câu. Khung cố định
        đúng 2 dòng, nhãn bên trong pack fill, phần thừa bị cắt.
        """
        frame = ctk.CTkFrame(parent, fg_color="transparent",
                             height=height)
        frame.grid_propagate(False)
        frame.pack_propagate(False)
        return frame

    def _stabilize_scrollbar(self, scrollable) -> None:
        """Thanh cuộn luôn hiện, bề ngang cố định.

        Thanh cuộn hiện/ẩn theo nội dung làm bề ngang khung dao
        động, chữ xuống dòng lại thành vòng lặp giật trên Windows.
        """
        try:
            # Chỉ cố định bề ngang, KHÔNG grid lại: thanh cuộn gốc
            # nằm ở hàng 1 cột 1 của khung cha, grid sai hàng sẽ
            # phá bố cục nội bộ của CTkScrollableFrame.
            scrollable._scrollbar.configure(width=14)
        except Exception:
            pass

    # -- lưu nền: SQLite commit không chặn luồng giao diện ----------
    def _save_worker(self) -> None:
        while True:
            item = self._save_queue.get()
            if item is None:
                return
            try:
                kind, payload = item
                if kind == "segment":
                    meeting_id, segment, idx = payload
                    self.store.save_segment(meeting_id, segment, idx)
                elif kind == "meeting":
                    self.store.save_meeting(payload)
                elif kind == "flush":
                    payload.set()
            except Exception:
                pass
            finally:
                self._save_queue.task_done()

    def _queue_save_segment(self, segment) -> None:
        self._save_queue.put((
            "segment",
            (self.meeting.id, copy.copy(segment),
             int(segment.start * 100))))

    def _queue_save_meeting(self) -> None:
        snapshot = copy.copy(self.meeting)
        snapshot.participants = list(self.meeting.participants)
        snapshot.agenda = list(self.meeting.agenda)
        snapshot.segments = []
        self._save_queue.put(("meeting", snapshot))

    def _flush_saves(self, timeout: float = 5.0) -> None:
        done = threading.Event()
        self._save_queue.put(("flush", done))
        done.wait(timeout)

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
        """Vẽ huy hiệu: luôn có trạng thái + mô hình + lượt dùng.

        Chỉ vẽ lại khi chữ/màu thật sự đổi; không còn đèn chớp theo
        hẹn giờ (chớp 450ms là một nguồn nhức mắt khi họp dài).
        """
        color = RECORD_RED if state == "error" else GREEN
        text = online_ai.badge_text(
            self.settings, state,
            usage=self._badge_usage_counts(), phase=True,
            compact=getattr(self, "compact", False),
            actual_source=getattr(self, "_actual_online_source", ""),
            fallback_reason=getattr(
                self, "_online_fallback_reason", ""),
            router_status=self._router_status_text())
        rendered = (text, color)
        if rendered == self._badge_rendered:
            return
        self._badge_rendered = rendered
        self.mode_badge.configure(text=text, text_color=color)

    def _set_online_light(self, state: str) -> None:
        """Đèn trạng thái online ở huy hiệu góc trên phải."""
        if getattr(self, "_online_light", None) == state:
            return
        self._online_light = state
        self._render_mode_badge(state)

    def _refresh_mode_badge(self) -> None:
        """Huy hiệu góc trên: nguồn/mô hình đang dùng + lượt miễn phí."""
        self._online_light = "idle"
        self._render_mode_badge("idle")
        if not getattr(self, "_badge_tick_started", False):
            self._badge_tick_started = True
            self.root.after(5000, self._badge_tick)

    def _router_status_text(self) -> str:
        router = getattr(self, "_source_router", None)
        if router is None or not router.sticky:
            return ""
        actual = getattr(self, "_actual_online_source", "")
        if actual and actual != router.sticky:
            return ""  # tránh huy hiệu nói hai nguồn khác nhau
        labels = {
            "gemini_live": online_ai.gemini_label(self.settings),
            "groq": "Groq",
            "cloudflare": "Cloudflare",
        }
        return router.status_text(labels)

    def _apply_online_source(self, source: str, reason: str = "",
                             force: bool = False) -> None:
        """Hiện nguồn đang dùng lên huy hiệu, gộp cập nhật dồn dập.

        Câu song song xong lệch thứ tự từng làm huy hiệu nhảy
        Groq/Cloudflare qua lại; nay cập nhật tự động được gộp
        1,2 giây và chỉ hiện bản mới nhất, còn người dùng tự đổi
        nguồn/kiểm tra kết nối thì hiện ngay (force).
        """
        if not force and source == self._actual_online_source:
            return
        self._badge_pending_source = (source, reason)
        if force:
            if self._badge_source_after is not None:
                try:
                    self.root.after_cancel(self._badge_source_after)
                except Exception:
                    pass
                self._badge_source_after = None
            self._flush_online_source()
            return
        if self._badge_source_after is None:
            self._badge_source_after = self.root.after(
                1200, self._flush_online_source)

    def _flush_online_source(self) -> None:
        self._badge_source_after = None
        pending = getattr(self, "_badge_pending_source", None)
        if pending is None:
            return
        self._badge_pending_source = None
        source, reason = pending
        changed = source != self._actual_online_source
        self._actual_online_source = source
        self._online_fallback_reason = reason
        self._render_mode_badge(
            getattr(self, "_online_light", "idle"))
        if changed and reason and source:
            self.set_status(
                f"⚠ {reason} · {self._router_status_text()}")

    def _badge_tick(self) -> None:
        """Cập nhật lượt dùng trực tiếp mỗi 5 giây (kể cả streaming)."""
        try:
            state = getattr(self, "_online_light", "idle")
            if state not in ("checking", "sending"):
                self._render_mode_badge(state)
            self.root.after(5000, self._badge_tick)
        except Exception:
            pass  # cửa sổ đã đóng

    def _vietnamese_entry(self, parent, placeholder=""):
        """Ô nhập Tk gốc màu theo giao diện, gõ VNI/Telex ra dấu."""
        entry = VietnameseEntry(
            parent, placeholder=placeholder, font=self._tk_font(10),
            bg=self._theme_color(CARD_ALT),
            fg=self._theme_color(TEXT),
            border=self._theme_color(BORDER),
            placeholder_fg=self._theme_color(MUTED),
            accent=self._theme_color(ACCENT))
        self._vietnamese_entries.append(entry)
        return entry

    def _refresh_vietnamese_entries(self) -> None:
        """Đổi màu/cỡ chữ ô nhập Tk gốc theo giao diện + tỷ lệ mới."""
        for entry in list(self._vietnamese_entries):
            try:
                entry.set_colors(
                    bg=self._theme_color(CARD_ALT),
                    fg=self._theme_color(TEXT),
                    border=self._theme_color(BORDER),
                    placeholder_fg=self._theme_color(MUTED),
                    accent=self._theme_color(ACCENT))
                entry.configure(font=self._tk_font(10))
            except Exception:
                pass

    def _form_entry(self, parent, row, placeholder):
        entry = self._vietnamese_entry(parent, placeholder)
        entry.grid(row=row, column=0, sticky="ew", pady=(0, 6))
        entry.bind("<FocusOut>", lambda _e: self.sync_form())
        entry.bind("<Return>", lambda _e: self.sync_form())
        return entry

    def _build_center(self, main) -> None:
        center = ctk.CTkFrame(main, fg_color="transparent")
        center.grid(row=0, column=1, sticky="nsew",
                    padx=(0, 6 if self.compact else 10))
        center.grid_rowconfigure(2, weight=1)
        center.grid_columnconfigure(0, weight=1)

        record_card = ctk.CTkFrame(center, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        record_card.grid(row=0, column=0, sticky="ew",
                         pady=(0, 6) if self.compact else (0, 10))
        record_card.grid_columnconfigure(1, weight=1)

        self.record_button = ctk.CTkButton(
            record_card, text="Bắt đầu ghi âm",
            image=_mic_image("idle", 40 if self.compact else 52),
            compound="top",
            width=76 if self.compact else 118,
            height=64 if self.compact else 98,
            corner_radius=52, fg_color=RECORD_RED, hover_color=RECORD_HOVER,
            border_width=7, border_color=RECORD_RING, text_color="white",
            font=_font(12 if self.compact else 14, bold=True),
            command=self.toggle_recording,
        )
        self.record_button.grid(row=0, column=0, rowspan=2,
                                padx=10 if self.compact else 16, pady=10)

        top_row = ctk.CTkFrame(record_card, fg_color="transparent")
        top_row.grid(row=0, column=1, sticky="ew", padx=(0, 14), pady=(8, 0))
        self.record_status = ctk.CTkLabel(
            top_row, text="Sẵn sàng ghi âm",
            font=_font(12 if self.compact else 14, bold=True),
            text_color=ACCENT, anchor="w", justify="left",
            wraplength=300)
        self.record_status.pack(side="left", expand=True, fill="x")
        self._bind_wrap(top_row, self.record_status, pad=110)
        self.timer_label = ctk.CTkLabel(
            top_row, text="00:00",
            font=_font(21 if self.compact else 26, bold=True))
        self.timer_label.pack(side="right")

        self.waveform = tk.Canvas(
            record_card, height=32 if self.compact else 66,
            highlightthickness=0, bd=0,
            bg="#E7E1FF" if self.settings.theme != "dark" else "#1C2440")
        self.waveform.grid(row=1, column=1, sticky="ew", padx=(0, 14))
        self.waveform.bind("<Configure>", lambda _e: self._draw_waveform())

        # Hàng điều khiển dùng lưới: màn hình gọn tự xuống 2 hàng
        # (tạm dừng/đánh dấu/mô hình, rồi CPU/chất lượng) thay vì
        # pack một hàng dài tràn khỏi thẻ ghi âm.
        controls = ctk.CTkFrame(record_card, fg_color="transparent")
        controls.grid(row=2, column=0, columnspan=2, sticky="ew",
                      padx=10 if self.compact else 14, pady=(6, 2))
        for _col in range(3):
            controls.grid_columnconfigure(_col, weight=1)
        self.pause_button = ctk.CTkButton(
            controls, text="⏸ Tạm dừng", width=92, state="disabled",
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.toggle_pause)
        self.pause_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ctk.CTkButton(
            controls,
            text="★ Đánh dấu (Ctrl+M)",
            width=110 if self.compact else 150,
            fg_color="#E8890C", hover_color="#C96F06",
            command=self.add_bookmark,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 6))
        self.model_menu = ctk.CTkOptionMenu(controls, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=MODELS, width=104 if self.compact else 118, command=self._on_model_changed)
        self.model_menu.grid(row=0, column=2, sticky="ew")
        self.model_menu.set(self.settings.model)
        self.device_menu = ctk.CTkOptionMenu(controls, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=list(DEVICE_LABELS.values()), width=92,
            command=self._on_device_changed)
        self.quality_menu = ctk.CTkOptionMenu(controls, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=list(QUALITY_LABELS.values()), width=92,
            command=self._on_quality_changed)
        # Luôn 2 hàng x 3 cột ở mọi kích thước: hàng 5 ô một dòng
        # bị cắt ô chất lượng khi phóng to trên màn hình 13.3 inch
        # (ảnh v1.0.77), còn 2 hàng thì mỗi ô đủ bề ngang hiện chữ.
        self.device_menu.grid(row=1, column=0, sticky="ew",
                              padx=(0, 6), pady=(6, 0))
        self.quality_menu.grid(row=1, column=1, sticky="ew",
                               padx=(0, 6), pady=(6, 0))
        self.device_menu.set(DEVICE_LABELS[self.settings.device])
        self.quality_menu.set(QUALITY_LABELS[self.settings.quality])
        # Micro nằm luôn ở ô thứ ba hàng điều khiển 2, bỏ hàng riêng:
        # mỗi hàng tiết kiệm được đều dồn cho khung chép lời.
        # Danh sách micro nạp ở luồng nền (import sounddevice +
        # quét thiết bị có thể chậm vài giây trên Windows): giao
        # diện hiện ngay với micro mặc định, nạp xong tự cập nhật.
        mic_names = ["Micro mặc định"]
        self.mic_menu = ctk.CTkOptionMenu(controls, fg_color=BTN_SOFT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, dropdown_hover_color=BTN_HOVER,
             values=mic_names, width=120, command=self._on_mic_changed)
        self.mic_menu.grid(row=1, column=2, sticky="ew", pady=(6, 0))
        if self.settings.microphone in mic_names:
            self.mic_menu.set(self.settings.microphone)
        _warn_box = self._fixed_height(
            record_card, 18 if self.compact else 20)
        _warn_box.grid(row=3, column=0, columnspan=2,
                       sticky="ew", padx=12, pady=(0, 6))
        self.level_warning = ctk.CTkLabel(
            _warn_box, text="", font=_font(11, bold=True),
            text_color=AMBER, anchor="w", justify="left",
            wraplength=320, height=18)
        self.level_warning.pack(fill="both", expand=True)
        self._bind_wrap(record_card, self.level_warning, pad=24)

        speaker_card = ctk.CTkFrame(center, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        speaker_card.grid(row=1, column=0, sticky="ew",
                          pady=(0, 6) if self.compact else (0, 8))
        ctk.CTkLabel(
            speaker_card,
            text=("NGƯỜI ĐANG NÓI (phím 1-9)" if self.compact else "NGƯỜI ĐANG NÓI  (bấm tên hoặc phím 1-9 khi đổi người phát biểu)"),
            font=_font(11, bold=True), text_color=MUTED,
            anchor="w", justify="left", wraplength=420,
        ).pack(anchor="w", fill="x", padx=12, pady=(6, 2))
        self.speaker_frame = ctk.CTkFrame(speaker_card, fg_color="transparent")
        self.speaker_frame.pack(fill="x", padx=12, pady=(0, 8))

        transcript_card = ctk.CTkFrame(center, corner_radius=16, fg_color=CARD, border_width=1, border_color=BORDER)
        transcript_card.grid(row=2, column=0, sticky="nsew")
        transcript_card.grid_rowconfigure(
            1, weight=1, minsize=104 if self.compact else 180)
        transcript_card.grid_columnconfigure(0, weight=1)
        head = ctk.CTkFrame(transcript_card, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=10,
                  pady=(6, 2) if self.compact else (8, 2))
        head.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(head, text="Bản chép lời" if self.compact
                     else "Bản chép lời trực tiếp",
                     font=_font(13 if self.compact else 15, bold=True)
                     ).grid(row=0, column=0, sticky="w")
        _live_box = self._fixed_height(head, 30 if self.compact else 34)
        _live_box.grid(row=0, column=1, sticky="ew", padx=(8, 6))
        self.live_status = ctk.CTkLabel(
            _live_box, text="", font=_font(10 if self.compact else 11),
            text_color=MUTED, anchor="nw", justify="left",
            wraplength=170,
            height=30 if self.compact else 34)
        self.live_status.pack(fill="both", expand=True)
        self._bind_wrap(head, self.live_status, pad=280)
        ctk.CTkButton(
            head, text="■ Dừng", width=60 if self.compact else 78,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.player.stop,
        ).grid(row=0, column=2, sticky="e", padx=(0, 6))
        ctk.CTkButton(
            head, text="▶ Phát" if self.compact else "▶ Phát lại",
            width=60 if self.compact else 82,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=lambda: self.play_from(0),
        ).grid(row=0, column=3, sticky="e")
        self.transcript_frame = ctk.CTkScrollableFrame(
            transcript_card, fg_color="transparent")
        self.transcript_frame.grid(row=1, column=0, sticky="nsew",
                                   padx=10, pady=(0, 4))
        self.transcript_frame.grid_columnconfigure(0, weight=1)
        self._stabilize_scrollbar(self.transcript_frame)

        # Dòng chữ tạm của streaming thật (Gemini Live): hiện dần
        # ngay khi đang nói, chốt câu xong thì xóa chữ. Chiều cao
        # giữ cố định và luôn chiếm chỗ: grid/grid_remove mỗi câu
        # làm khung chép lời nhảy lên xuống liên tục, rất nhức mắt
        # khi họp dài.
        # Khung cố định đúng 2 dòng: chữ tạm dài thêm dòng không
        # còn đẩy khung chép lời co lại (nguồn giật rõ nhất trên
        # máy thật), chữ hiện chỉ giữ đoạn cuối vừa 2 dòng.
        _partial_box = self._fixed_height(
            transcript_card, 40 if self.compact else 48)
        _partial_box.grid(row=2, column=0, sticky="ew",
                          padx=12, pady=(0, 4))
        self.partial_label = ctk.CTkLabel(
            _partial_box, text="", font=_font(12),
            text_color=MUTED, wraplength=420, justify="left",
            anchor="nw",
            height=40 if self.compact else 48)
        self.partial_label.pack(fill="both", expand=True)
        self._bind_wrap(transcript_card, self.partial_label, pad=36)

        note_row = ctk.CTkFrame(transcript_card, fg_color="transparent")
        note_row.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 6))
        note_row.grid_columnconfigure(0, weight=1)
        self.note_entry = self._vietnamese_entry(
            note_row,
            "Ghi chú nhanh trong lúc họp, Enter để chèn vào biên bản...")
        self.note_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.note_entry.bind("<Return>", lambda _e: self.add_note())
        ctk.CTkButton(note_row, text="Chèn ghi chú", width=104,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
                      command=self.add_note).grid(row=0, column=1)

        # Nút xuất một hàng duy nhất nhãn ngắn: hai hàng như trước
        # ăn chiều cao của khung chép lời và hàng dưới bị cắt ở
        # mép dưới cửa sổ 13.3 inch (ảnh v1.0.78).
        export_row = ctk.CTkFrame(transcript_card, fg_color="transparent")
        export_row.grid(row=4, column=0, sticky="ew", padx=10,
                        pady=(0, 6) if self.compact else (0, 8))
        export_items = [
            ("📄 Word", "docx", True), ("TXT", "txt", False),
            ("MD", "md", False), ("SRT", "srt", False),
            ("JSON", "json", False), ("CSV", "csv", False),
        ]
        for _col in range(len(export_items) + 1):
            export_row.grid_columnconfigure(
                _col, weight=2 if _col == 0 else 1)
        for _col, (label, kind, primary) in enumerate(export_items):
            ctk.CTkButton(
                export_row, text=label,
                height=28 if self.compact else 30,
                font=_font(11, bold=primary),
                fg_color=ACCENT if primary else BTN_SOFT,
                hover_color=ACCENT_HOVER if primary else BTN_HOVER,
                text_color="white" if primary else TEXT,
                command=lambda k=kind: self.export(k),
            ).grid(row=0, column=_col, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            export_row, text="Chuyển lại",
            height=28 if self.compact else 30, font=_font(11),
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.retranscribe_all,
        ).grid(row=0, column=len(export_items), sticky="ew")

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
        self.tabs.grid(row=0, column=0, sticky="nsew",
                       padx=5 if self.compact else 8,
                       pady=5 if self.compact else 8)

        minutes_tab = self.tabs.add("Biên bản")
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
        self.auto_minutes_var = ctk.BooleanVar(
            value=self.settings.auto_rewrite_minutes)
        ctk.CTkSwitch(
            tools,
            text=("Tự viết lại AI khi họp" if self.compact
                  else "Tự viết lại bằng AI khi đang họp"),
            variable=self.auto_minutes_var, font=_font(11),
            progress_color=ACCENT, text_color=TEXT,
            command=self._on_auto_minutes_toggled,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.ai_button = ctk.CTkButton(
            tools, text="✨ Viết lại" if self.compact
            else "✨ Viết lại bằng AI", height=28,
            font=_font(11 if self.compact else 12, bold=True),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
            command=self.rewrite_with_ai,
        )
        self.ai_button.grid(row=1, column=0, sticky="ew", padx=(0, 3))
        ctk.CTkButton(
            tools, text="Lưu sửa" if self.compact
            else "Lưu bản đã sửa", height=28,
            font=_font(11 if self.compact else 12),
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self.save_minutes_override,
        ).grid(row=1, column=1, sticky="ew", padx=(3, 0))
        _ai_box = self._fixed_height(tools, 32 if self.compact else 36)
        _ai_box.grid(row=2, column=0, columnspan=2, sticky="ew",
                     pady=(4, 0))
        self.auto_ai_status = ctk.CTkLabel(
            _ai_box, text="", font=_font(10), text_color=MUTED,
            anchor="nw", wraplength=240, justify="left",
            height=32 if self.compact else 36)
        self.auto_ai_status.pack(fill="both", expand=True)
        self._bind_wrap(tools, self.auto_ai_status, pad=24)
        self.minutes_text = ctk.CTkTextbox(
            minutes_tab, wrap="word",
            font=_font(11 if self.compact else 12),
            fg_color=CARD_ALT, text_color=TEXT, border_width=1,
            border_color=BORDER)
        self.minutes_text.grid(row=1, column=0, sticky="nsew",
                               padx=(0, 2))

        actions_tab = self.tabs.add(
            "Việc làm" if self.compact else "Việc cần làm")
        actions_tab.grid_rowconfigure(0, weight=1)
        actions_tab.grid_columnconfigure(0, weight=1)
        self.actions_frame = ctk.CTkScrollableFrame(
            actions_tab, fg_color="transparent")
        self.actions_frame.grid(row=0, column=0, sticky="nsew")
        self.actions_frame.grid_columnconfigure(0, weight=1)
        self._stabilize_scrollbar(self.actions_frame)

        stats_tab = self.tabs.add("Thống kê")
        stats_tab.grid_rowconfigure(0, weight=1)
        stats_tab.grid_columnconfigure(0, weight=1)
        self.stats_frame = ctk.CTkScrollableFrame(
            stats_tab, fg_color="transparent")
        self.stats_frame.grid(row=0, column=0, sticky="nsew")
        self.stats_frame.grid_columnconfigure(0, weight=1)
        self._stabilize_scrollbar(self.stats_frame)

    def _build_status_bar(self) -> None:
        bar = ctk.CTkFrame(self.root, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="ew",
                 padx=10 if self.compact else 16,
                 pady=(0, 6) if self.compact else (0, 8))
        bar.grid_columnconfigure(0, weight=1)
        _status_box = self._fixed_height(
            bar, 28 if self.compact else 36)
        _status_box.grid(row=0, column=0, sticky="ew")
        self.status_label = ctk.CTkLabel(
            _status_box, text="Sẵn sàng",
            font=_font(10 if self.compact else 11),
            text_color=MUTED, anchor="nw", justify="left",
            wraplength=520, height=28 if self.compact else 36)
        self.status_label.pack(fill="both", expand=True)
        self._bind_wrap(bar, self.status_label,
                         pad=300 if self.compact else 430)
        ctk.CTkLabel(
            bar,
            text=("Ctrl+R ghi/dừng · Ctrl+M mốc · 1-9 người nói"
                  if self.compact else
                  "Phím tắt: Ctrl+R ghi/dừng · Ctrl+P tạm dừng · "
                  "Ctrl+M đánh dấu · Ctrl+S lưu · 1-9 đổi người nói"),
            font=_font(10 if self.compact else 11),
            text_color=MUTED, anchor="e", justify="right",
        ).grid(row=0, column=1, sticky="e", padx=(10, 0))

    # ------------------------------------------------------------------
    # Trạng thái / thông báo
    # ------------------------------------------------------------------
    def set_status(self, text: str) -> None:
        # Gộp trạng thái dồn dập (mỗi câu một dòng "Đã tự lưu...")
        # thành tối đa 1 lần/giây; bản mới nhất luôn được hiện ở
        # vòng poll kế tiếp qua _flush_status_gates.
        # Log lỗi vận hành ẩn danh: ghi âm/API/AI văn bản.
        low = text.lower()
        if any(k in low for k in ("lỗi", "không kết nối", "từ chối",
                                  "hết hạn mức", "mất mạng", "thất bại")):
            try:
                from .telemetry import report_message
                cat = ("api" if any(k in low for k in
                       ("api", "kết nối", "gemini", "groq", "cloudflare"))
                       else "ai-text" if "viết lại" in low or "biên bản" in low
                       else "recording")
                report_message(self.settings, APP_VERSION, cat, text)
            except Exception:
                pass
        shown = self._status_gate.offer(text, time.monotonic())
        if shown is not None:
            self._set_label(self.status_label, shown)

    def _flush_status_gates(self) -> None:
        now = time.monotonic()
        shown = self._status_gate.flush(now)
        if shown is not None:
            self._set_label(self.status_label, shown)
        live = self._live_status_gate.flush(now)
        if live is not None:
            self._set_label(self.live_status, live)

    def _toggle_theme(self) -> None:
        self.settings.theme = "light" if self.settings.theme == "dark" else "dark"
        ctk.set_appearance_mode(self.settings.theme)
        self.theme_button.configure(
            text="☀ Sáng" if self.settings.theme == "dark" else "🌙 Tối")
        self.waveform.configure(
            bg="#1C2440" if self.settings.theme == "dark" else "#E7E1FF")
        self._wave_size = (0, 0)  # vẽ lại sóng âm theo màu nền mới
        self._refresh_vietnamese_entries()
        self._draw_waveform(force=True)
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

    def _update_library_toolbar(self) -> None:
        """Cập nhật số đã chọn + khóa/mở các nút chọn/xóa hàng loạt."""
        count = len(self._library_selected)
        if self._library_delete_button is not None:
            self._library_delete_button.configure(
                text=f"Xóa đã chọn ({count})",
                state="normal" if count else "disabled")
        if self._library_clear_button is not None:
            self._library_clear_button.configure(
                state="normal" if count else "disabled")
        if self._library_select_all_button is not None:
            all_selected = bool(self._library_visible_ids) and (
                count >= len(self._library_visible_ids))
            self._library_select_all_button.configure(
                state="disabled" if all_selected
                or not self._library_visible_ids else "normal")

    def _on_library_checkbox(self, meeting_id: str, variable) -> None:
        # Chỉ cập nhật lựa chọn + thanh công cụ, không dựng lại cả
        # thư viện để tránh giật/nhảy vị trí cuộn khi tích chọn.
        self._library_selected = toggle_selection(
            self._library_selected, meeting_id, bool(variable.get()))
        self._update_library_toolbar()

    def _library_select_all(self) -> None:
        self._library_selected = set(self._library_visible_ids)
        self.refresh_library()

    def _library_clear_selection(self) -> None:
        self._library_selected = set()
        self.refresh_library()

    def refresh_library(self, preserve_scroll: bool = False) -> None:
        # Gõ thông tin biên bản rồi rời ô (FocusOut -> sync_form)
        # không được làm danh sách thư viện nhảy về đầu: khung cố
        # định, vị trí cuộn bên trong cũng giữ nguyên.
        _scroll_top = None
        if preserve_scroll:
            try:
                _scroll_top = self.library_frame._parent_canvas.yview()[0]
            except Exception:
                _scroll_top = None
        for child in self.library_frame.winfo_children():
            child.destroy()
        query = normalize_vietnamese_text(self.search_entry.get())
        meetings = self.store.list_meetings(query)[:30]
        # Lựa chọn chỉ giữ các cuộc họp còn đang hiện: tìm kiếm lọc
        # bớt hay cuộc họp vừa bị xóa thì tự rơi khỏi danh sách chọn.
        self._library_visible_ids = [item["id"] for item in meetings]
        self._library_selected = prune_selection(
            self._library_selected, self._library_visible_ids)
        self._update_library_toolbar()

        def _restore_scroll() -> None:
            if _scroll_top is None:
                return
            try:
                self.library_frame._parent_canvas.yview_moveto(
                    _scroll_top)
            except Exception:
                pass

        if not meetings:
            ctk.CTkLabel(
                self.library_frame, text="Chưa có cuộc họp nào.",
                font=_font(11), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=6, pady=6)
            self.root.after_idle(_restore_scroll)
            return
        status_labels = {
            "draft": "Bản nháp", "recording": "Đang ghi",
            "interrupted": "Ghi dở - đã khôi phục", "done": "Hoàn tất",
        }
        for row, item in enumerate(meetings):  # thư viện dài không dựng hàng trăm nút CTk
            frame = ctk.CTkFrame(self.library_frame, fg_color="transparent")
            frame.grid(row=row, column=0, sticky="ew", pady=2)
            frame.grid_columnconfigure(2, weight=1)
            when = datetime.fromtimestamp(item["created_at"]).strftime(
                "%d/%m/%Y %H:%M")
            duration = format_clock(item["duration_sec"]) if item["duration_sec"] else "--:--"
            active = item["id"] == self.meeting.id
            # Số thứ tự theo đúng vị trí đang hiện trong thư viện.
            ctk.CTkLabel(
                frame, text=f"{row + 1}.", width=28,
                font=_font(11, bold=True),
                text_color=ACCENT if active else MUTED,
            ).grid(row=0, column=0, padx=(0, 2))
            # Ô tích chọn để xóa nhiều cuộc họp cùng lúc; tích ô
            # không mở cuộc họp, nhấn vào tên mới mở như trước.
            checked = tk.BooleanVar(
                value=item["id"] in self._library_selected)
            ctk.CTkCheckBox(
                frame, text="", width=24, checkbox_width=18,
                checkbox_height=18, variable=checked,
                fg_color=ACCENT, hover_color=ACCENT_HOVER,
                border_color=BORDER,
                command=lambda mid=item["id"], var=checked:
                    self._on_library_checkbox(mid, var),
            ).grid(row=0, column=1, padx=(0, 4))
            button = ctk.CTkButton(
                frame,
                text=f"{'▶ ' if active else ''}{item['title']}\n"
                     f"{when} · {duration} · {status_labels.get(item['status'], item['status'])}",
                anchor="w", height=54, font=_font(11, bold=active),
                fg_color=ACCENT if active else BTN_SOFT, hover_color=ACCENT_HOVER if active else BTN_HOVER,
                text_color="white" if active else TEXT,
                command=lambda mid=item["id"]: self.open_meeting(mid),
            )
            button.grid(row=0, column=2, sticky="ew", padx=(0, 4))
            ctk.CTkButton(
                frame, text="✕", width=30, height=54,
                fg_color="transparent", text_color=RECORD_RED,
                hover_color=BTN_HOVER,
                command=lambda mid=item["id"], title=item["title"]:
                    self.delete_meeting(mid, title),
            ).grid(row=0, column=3)
        self.root.after_idle(_restore_scroll)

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
        self._library_selected.discard(meeting_id)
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

    def delete_selected_meetings(self) -> None:
        """Xóa một lần tất cả cuộc họp đã tích chọn trong thư viện."""
        ids, current_deleted, next_id = delete_plan(
            self._library_selected, self._library_visible_ids,
            self.meeting.id)
        if not ids:
            return
        if self.recorder.recording and self.meeting.id in ids:
            messagebox.showwarning(
                "Đang ghi âm",
                "Danh sách đã chọn có cuộc họp đang ghi âm.\n"
                "Hãy dừng ghi âm hoặc bỏ chọn cuộc họp đó rồi xóa lại.")
            return
        titles = {item["id"]: item["title"]
                  for item in self.store.list_meetings()}
        lines = [f"• {titles.get(mid, 'Cuộc họp')}" for mid in ids[:10]]
        if len(ids) > 10:
            lines.append(f"• … và {len(ids) - 10} cuộc họp khác")
        if not messagebox.askyesno(
                "Xóa các cuộc họp đã chọn",
                f"Xóa {len(ids)} cuộc họp đã chọn khỏi thư viện?\n\n"
                + "\n".join(lines)
                + "\n\nBiên bản và bản chép lời sẽ bị xóa vĩnh viễn."):
            return
        delete_audio = messagebox.askyesno(
            "Xóa file ghi âm",
            f"Xóa luôn file ghi âm của {len(ids)} cuộc họp này khỏi máy?")
        for meeting_id in ids:
            self.store.delete_meeting(
                meeting_id, delete_audio=delete_audio)
        self._library_selected = set()
        if current_deleted:
            # Cuộc họp đang mở vừa bị xóa: mở cuộc họp còn lại đầu
            # tiên trong thư viện, không còn thì tạo cuộc họp mới
            # trống để giao diện không trỏ vào dữ liệu đã xóa.
            loaded = (self.store.load_meeting(next_id)
                      if next_id else None)
            if loaded is not None:
                self.player.stop()
                self.meeting = loaded
                self.current_speaker = "Chưa xác định"
                self.diarizer.reset()
                self._manual_speaker_override = ""
            else:
                self.meeting = Meeting(
                    template=self.settings.template,
                    chair=self.settings.default_chair,
                    secretary=self.settings.default_secretary,
                )
                self.store.save_meeting(self.meeting)
            self._show_meeting()
        self.refresh_library()
        self.set_status(f"Đã xóa {len(ids)} cuộc họp đã chọn")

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
        self._row_limit = 60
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
        meeting.title = (normalize_vietnamese_text(self.title_entry.get())
                         or "Cuộc họp mới")
        meeting.location = normalize_vietnamese_text(
            self.location_entry.get())
        meeting.chair = normalize_vietnamese_text(self.chair_entry.get())
        meeting.secretary = normalize_vietnamese_text(
            self.secretary_entry.get())
        self.store.save_meeting(meeting)
        # Điền chủ trì/thư ký là có ngay thẻ người nói; chưa chọn ai
        # thì mặc định chủ trì đang nói.
        if self.current_speaker == "Chưa xác định" and meeting.chair:
            self.current_speaker = meeting.chair
        self._rebuild_speaker_chips()
        self.refresh_minutes_panels()
        self.refresh_library(preserve_scroll=True)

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
        name = normalize_vietnamese_text(self.participant_entry.get())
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
            _lbl = ctk.CTkLabel(frame, text=f"• {name}", font=_font(11),
                                anchor="w", justify="left",
                                wraplength=190)
            _lbl.grid(row=0, column=0, sticky="ew")
            self._bind_wrap(frame, _lbl, pad=36)
            ctk.CTkButton(
                frame, text="✕", width=24, height=22, fg_color="transparent",
                text_color=RECORD_RED, hover_color=BTN_HOVER,
                command=lambda n=name: self._remove_participant(n),
            ).grid(row=0, column=1)

    def add_agenda(self) -> None:
        item = normalize_vietnamese_text(self.agenda_entry.get())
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
            _lbl = ctk.CTkLabel(frame, text=f"{row + 1}. {item}",
                                font=_font(11), anchor="w",
                                wraplength=190, justify="left")
            _lbl.grid(row=0, column=0, sticky="ew")
            self._bind_wrap(frame, _lbl, pad=36)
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

    def _speaker_names(self) -> list[str]:
        """Thứ tự người nói mặc định: chủ trì, thư ký, thành phần."""
        ordered = []
        for name in ([self.meeting.chair, self.meeting.secretary]
                     + list(self.meeting.participants)):
            name = (name or "").strip()
            if name and name not in ordered:
                ordered.append(name)
        return ordered

    def _rebuild_speaker_chips(self) -> None:
        base = self._speaker_names()
        detected = [c.label for c in self.diarizer.speakers
                    if c.label not in base]
        names = base + detected + ["Chưa xác định"]
        if names == self._speaker_chip_names and self._speaker_buttons:
            # Danh sách không đổi (trường hợp thường gặp nhất: chỉ
            # đổi người đang nói) — chỉ đổi màu hai thẻ liên quan,
            # không phá/dựng lại toàn bộ thẻ gây nhấp nháy.
            for name, button in self._speaker_buttons.items():
                active = name == self.current_speaker
                state = (active, self._speaker_color(name))
                if getattr(button, "_chip_state", None) != state:
                    button._chip_state = state
                    # Chỉ đổi màu, không đổi đậm/nhạt chữ: đổi font
                    # làm chữ vẽ lại và bề ngang thẻ dao động.
                    self._layout_counter.record(
                        "speaker_chip", time.monotonic())
                    button.configure(
                        fg_color=state[1] if active else BTN_SOFT,
                        text_color="white" if active else TEXT)
            return
        self._speaker_chip_names = list(names)
        for child in self.speaker_frame.winfo_children():
            child.destroy()
        self._speaker_buttons = {}
        _cols = 3 if getattr(self, "compact", False) else 4
        for index, name in enumerate(names):
            active = name == self.current_speaker
            button = ctk.CTkButton(
                self.speaker_frame,
                text=(f"{index + 1}. {name}"
                      + (" (chủ trì)" if name == self.meeting.chair
                         else " (thư ký)"
                         if name == self.meeting.secretary else "")
                      if index < 9 else name),
                height=26, font=_font(11 if _cols == 3 else 12,
                                      bold=active),
                fg_color=self._speaker_color(name) if active else BTN_SOFT,
                text_color="white" if active else TEXT,
                command=lambda n=name: self.set_speaker(n),
            )
            button.grid(row=index // _cols, column=index % _cols,
                        sticky="ew", padx=3, pady=3)
            self.speaker_frame.grid_columnconfigure(
                index % _cols, weight=1)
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
        """Chuỗi dự phòng từng câu Groq -> Cloudflare.

        Gemini đứng đầu chuỗi ưu tiên nhưng chép qua streaming riêng;
        khi streaming lỗi, câu nói đi tiếp Groq rồi Cloudflare bất kể
        nguồn đang chọn trong Cài đặt.
        """
        chain = [item for item in online_ai.priority_chain(self.settings)
                 if item["source"] in ("groq", "cloudflare")]
        first = chain[0] if chain else {}
        return {
            "enabled": self.settings.online_enabled,
            "api_key": first.get("api_key", ""),
            "mode": self.settings.stt_mode,
            "stt_model": self.settings.groq_stt_model,
            "base_url": first.get("base_url", ""),
            "proxy_url": (self.settings.proxy_url
                          if first.get("using_proxy") else ""),
            "proxy_token": (self.settings.proxy_token
                            if first.get("using_proxy") else ""),
            "client_id": self.settings.client_id,
            "source_label": first.get("label", ""),
            "chain": chain,
            "router": self._source_router,
            "preferred_source": getattr(
                self.settings, "online_preferred_source", ""),
            "all_sources": [item["source"] for item in
                            online_ai.priority_chain(self.settings)],
        }

    def _prewarm_background(self) -> None:
        def mic_worker() -> None:
            try:
                devices = list_input_devices()
            except Exception:
                devices = []
            self.events.put(("microphones", devices))
        threading.Thread(target=mic_worker, daemon=True,
                         name="mic-list").start()
        try:
            self.transcriber.configure(
                self.settings.model, self.settings.device,
                self.settings.beam_size, self.settings.glossary,
                online_config=self._online_config())
            self.transcriber.prewarm()
        except Exception:
            pass
        if self.settings.online_enabled and \
                online_ai.gemini_mode(self.settings):
            key = self.settings.gemini_api_key

            def gemini_worker() -> None:
                try:
                    model = gemini_live.check_gemini_live(
                        key, timeout=4.0)
                except Exception:
                    return
                self.events.put(("gemini_prewarmed", model))
            threading.Thread(target=gemini_worker, daemon=True,
                             name="gemini-prewarm").start()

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
        # Ghi âm NGAY khi bấm: mở micro + ghi WAV + đệm âm thanh
        # trước mọi việc khác; cấu hình chép lời/kết nối API chạy
        # sau trong lúc tiếng đã được ghi và đệm lại, không mất
        # tiếng đầu buổi dù API/mô hình chưa sẵn sàng.
        self._pre_stream_chunks.clear()
        self._record_started_at = time.monotonic()
        self._first_text_seen = False
        try:
            self.recorder.start(audio_path, self._mic_index())
        except Exception as exc:
            messagebox.showerror(
                "Không mở được micro",
                f"{exc}\n\nHãy kiểm tra micro và quyền truy cập micro của "
                "Windows (Cài đặt > Quyền riêng tư > Micro).")
            return
        self.transcriber.configure(
            self.settings.model, self.settings.device,
            self.settings.beam_size, self.settings.glossary,
            online_config=self._online_config())
        self.transcriber.start()
        # Tắt GC tự động trong lúc ghi: thu gom rác trên hàng nghìn
        # widget gây khựng ngẫu nhiên; dọn một lần khi dừng ghi.
        gc.disable()
        self._gemini_fallback = False
        self._gemini_banner = ""
        self._gemini_sliced_fallback = []
        self._sync_gemini_streamer()
        # Tự kiểm tra online ngay đầu buổi (luồng nền, tối đa 5 giây):
        # lỗi thì báo rõ nguyên nhân và chép dự phòng nhanh từ câu đầu,
        # thay vì họp nhiều phút không ra chữ mới biết online chết.
        # Nguồn Gemini Live tự báo lỗi qua streamer nên không cần.
        if self.settings.online_enabled and \
                not online_ai.gemini_mode(self.settings):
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
        self.record_button.configure(
            text="● Đang thu âm · Dừng & hoàn tất",
            image=_mic_image("recording", 40 if self.compact else 52))
        self._record_blink_on = True
        self.root.after(600, self._blink_record_button)
        self.pause_button.configure(state="normal", text="⏸ Tạm dừng")
        self.record_status.configure(
            text=f"Đang ghi âm · {self.current_speaker}", text_color=RECORD_RED)
        self.live_status.configure(
            text="Chữ và biên bản sẽ hiện dần trong lúc họp...")
        self.set_status(
            "Đang ghi âm ngay; đang kết nối nguồn chép lời, "
            "âm thanh được đệm lại không mất tiếng...")
        self.live_status.configure(
            text="Đang ghi + đệm âm thanh · đang kết nối nguồn "
                 "chép lời...")
        # Thư viện dựng lại sau, không chặn nút ghi/chữ đầu tiên.
        self.root.after(300, self.refresh_library)

    def _blink_record_button(self) -> None:
        """Nút ghi chớp đỏ + dấu ● khi đang thu âm."""
        if not self.recorder.recording or self.stopping:
            return
        self._record_blink_on = not getattr(
            self, "_record_blink_on", True)
        on = self._record_blink_on
        try:
            self.record_button.configure(
                text=("● Đang thu âm · Dừng & hoàn tất" if on
                      else "○ Đang thu âm · Dừng & hoàn tất"),
                fg_color=RECORD_RED if on else RECORD_HOVER)
        except Exception:
            return
        self.root.after(600, self._blink_record_button)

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
            self.record_button.configure(
                image=_mic_image("recording", 40 if self.compact else 52))
            self.record_status.configure(
                text=f"Đang ghi âm · {self.current_speaker}",
                text_color=RECORD_RED)
        else:
            self.recorder.pause()
            self.pause_button.configure(text="▶ Tiếp tục ghi")
            self.record_button.configure(
                image=_mic_image("paused", 40 if self.compact else 52))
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
        gc.enable()
        threading.Thread(target=gc.collect, daemon=True).start()
        self._flush_saves()
        self.transcriber.flush()
        self.meeting.duration_sec = duration
        self.meeting.ended_at = time.time()
        self.stopping = True
        self._stopping_since = time.monotonic()
        self._auto_exported_path = ""
        self.sync_form()
        self.record_button.configure(
            text="Bắt đầu ghi âm",
            image=_mic_image("idle", 40 if self.compact else 52))
        self.pause_button.configure(state="disabled", text="⏸ Tạm dừng")
        self.record_status.configure(
            text="Đang hoàn tất chuyển lời...", text_color=AMBER)
        self.store.save_meeting(self.meeting)
        self._maybe_finalize()

    def _maybe_finalize(self) -> None:
        if not self.stopping:
            return
        # Bước đầu của chốt họp: xả hàng đợi chép lời pending.
        # Chờ tối đa 8 giây cho câu cuối về; quá hạn vẫn đi tiếp vì
        # bước chép lại chính xác toàn bộ bản ghi ngay sau đó sẽ
        # bao trọn nội dung, không mất chữ.
        if self.transcriber.pending > 0 and \
                time.monotonic() - self._stopping_since < 8.0:
            self.record_status.configure(
                text="Đang hoàn chỉnh nội dung... xả hàng đợi chép lời",
                text_color=AMBER)
            return
        self.stopping = False
        notes = []
        if self.transcriber.pending > 0:
            notes.append(
                "Một số câu chép trực tiếp chưa về kịp; bản ghi âm "
                "vẫn đầy đủ cho bước chép lại chính xác.")
        self._finalize_meeting_async(notes)

    def _final_rewrite_allowed(self) -> bool:
        return not (self._auto_ai.manual_lock
                    or self._minutes_user_edited()
                    or not self.auto_minutes_var.get()
                    or not self._auto_ai_online_ready())

    def _final_rewrite_fn(self, snapshot):
        """Viết lại AI theo chuỗi ưu tiên Gemini -> Groq -> Cloudflare."""
        return lambda: self._rewrite_chain_text(snapshot)[0]

    def _rewrite_chain_text(self, snapshot, current_minutes="",
                            new_segments=None, cancel=None,
                            progress=None, timeout=None):
        """Thử viết lại lần lượt Gemini -> Groq -> Cloudflare.

        Trả (văn bản, source đã dùng, [(source, lý do lỗi)]); hết
        chuỗi ném lỗi để tầng trên giữ biên bản theo luật.
        """
        settings = self.settings
        attempts = []
        for item in online_ai.priority_chain(settings):
            source = item["source"]
            if source == "gemini_live":
                def gemini_fn(item=item):
                    return ai_summary.rewrite_minutes_with_gemini(
                        snapshot, settings.organization,
                        item["api_key"], settings.gemini_model,
                        timeout=timeout or 90,
                        on_model_used=lambda m: self.events.put(
                            ("gemini_model_resolved", m)),
                        current_minutes=current_minutes,
                        new_segments=new_segments)
                attempts.append((source, item["label"], gemini_fn))
            else:
                def groq_fn(item=item):
                    return online_ai.rewrite_minutes_groq(
                        snapshot, organization=settings.organization,
                        place=settings.place, api_key=item["api_key"],
                        model=settings.groq_chat_model,
                        progress=progress, cancel=cancel,
                        base_url=item["base_url"],
                        client_id=settings.client_id,
                        current_minutes=current_minutes,
                        new_segments=new_segments)
                attempts.append((source, item["label"], groq_fn))
        if not settings.online_enabled or not attempts:
            raise online_ai.OnlineAIError(
                "Chưa bật AI online hoặc chưa có khóa/mã API nào.")
        self._source_router.set_sources(
            [item["source"] for item in
             online_ai.priority_chain(settings)])
        text, source, failures = online_ai.run_priority_chain(
            attempts, router=self._source_router)
        reason = "; ".join(
            f"{online_ai.ONLINE_SOURCE_LABELS.get(src, src)} {why}"
            for src, why in failures)
        self.events.put(("online_source", (source, reason)))
        return text, source, failures

    def _finalize_meeting_async(self, notes=None) -> None:
        """Chốt họp đúng thứ tự: chép lại chính xác -> AI viết biên
        bản -> xuất Word sau cùng, đúng một lần.

        Hủy/lỗi ở bước nào cũng xuất bản tốt nhất đang có kèm ghi
        chú. Tắt "Tự xuất Word" thì vẫn hoàn chỉnh nội dung nhưng
        không xuất file.
        """
        notes = list(notes or [])
        snapshot = copy.deepcopy(self.meeting)
        meeting_id = self.meeting.id
        settings = self.settings
        export = bool(settings.auto_export_word
                      and self.meeting.duration_sec > 0
                      and not self._auto_exported_path)
        path = self.meeting.audio_path
        retranscribe = bool(
            settings.auto_final_transcribe and path
            and os.path.exists(path)
            and self.meeting.duration_sec >= 20
            and self._final_pass_meeting_id != self.meeting.id
            and not self.busy_file)
        if retranscribe and self.meeting.duration_sec > 45 * 60 and \
                not messagebox.askyesno(
                    "Chép lại chính xác cuối buổi",
                    "Cuộc họp dài hơn 45 phút. Chép lại toàn bộ ở chế "
                    "độ chính xác nhất có thể mất khá lâu trên máy "
                    "yếu, và file Word chỉ xuất sau khi hoàn chỉnh "
                    "nội dung.\n\nChạy lượt chép lại ngay bây giờ? "
                    "(Chọn No để giữ bản chép trực tiếp rồi viết biên "
                    "bản và xuất Word.)"):
            retranscribe = False
            notes.append(
                "Đã bỏ qua chép lại chính xác theo lựa chọn; giữ bản "
                "chép trực tiếp.")
        rewrite_allowed = self._final_rewrite_allowed()
        if not retranscribe and not export and not rewrite_allowed:
            self._complete_meeting()
            return
        if retranscribe:
            self._final_pass_meeting_id = self.meeting.id
        start_override = self.meeting.summary_override
        cancel = threading.Event()
        self._finalize_cancel = cancel
        self._file_cancel = cancel
        self._final_pass_active = True
        self.busy_file = True
        self._show_finalize_dialog(export)
        self.record_status.configure(
            text=finalize.progress_text(1), text_color=AMBER)
        self.set_status(
            "Đang hoàn chỉnh nội dung cuộc họp: 1/3 chép lại chính "
            "xác, 2/3 AI viết biên bản, 3/3 xuất Word sau cùng.")

        old_speech = list(snapshot.speech_segments)

        def retranscribe_fn(cancel_event, progress_cb):
            collected: list[Segment] = []
            transcribe_file(
                self.models, path, settings.model, settings.device,
                5, settings.glossary, on_segment=collected.append,
                on_status=progress_cb, cancel_event=cancel_event)
            if collected and old_speech:
                assign_speakers(collected, old_speech)
            return collected

        def rewrite_factory(meeting_snapshot):
            if not rewrite_allowed:
                return None
            return self._final_rewrite_fn(meeting_snapshot)

        def worker() -> None:
            try:
                result = finalize.finalize_meeting(
                    snapshot, settings.organization, settings.place,
                    folder=settings.export_folder,
                    retranscribe_fn=(retranscribe_fn
                                     if retranscribe else None),
                    rewrite_factory=rewrite_factory,
                    export=export,
                    progress_fn=lambda step, text: self.events.put(
                        ("finalize_progress", (step, text))),
                    cancel_event=cancel, initial_notes=notes)
                self.events.put(("final_export_done", (
                    meeting_id, result, snapshot.summary_override,
                    start_override)))
            except Exception as exc:
                self.events.put(("final_export_error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _show_finalize_dialog(self, export: bool) -> None:
        """Hộp tiến trình chốt họp 1/3-3/3, có nút hủy an toàn."""
        self._close_final_dialog()
        dialog = ctk.CTkToplevel(self.root)
        dialog.title("Hoàn chỉnh nội dung cuộc họp")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        ctk.CTkLabel(
            dialog,
            text=("App hoàn chỉnh toàn bộ nội dung trước, xuất Word "
                  "sau cùng:\n1/3 chép lại chính xác toàn bộ bản ghi"
                  "\n2/3 AI viết biên bản\n3/3 xuất Word"
                  + ("" if export else
                     " (đang tắt tự xuất Word nên chỉ hoàn chỉnh "
                     "nội dung)")),
            font=_font(12), justify="left", wraplength=460,
        ).pack(padx=16, pady=(14, 6))
        self._final_dialog_label = ctk.CTkLabel(
            dialog, text=finalize.progress_text(1), font=_font(11),
            text_color=MUTED, wraplength=460, justify="left")
        self._final_dialog_label.pack(padx=16, pady=(0, 8))
        self._finalize_cancel_button = ctk.CTkButton(
            dialog,
            text=("Hủy bước đang chạy, xuất Word bản hiện có"
                  if export else "Hủy, giữ nội dung hiện có"),
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=self._cancel_finalize,
        )
        self._finalize_cancel_button.pack(padx=16, pady=(0, 14))
        dialog.protocol("WM_DELETE_WINDOW", self._cancel_finalize)
        self._final_dialog = dialog

    def _cancel_finalize(self) -> None:
        cancel = getattr(self, "_finalize_cancel", None)
        if cancel is not None:
            cancel.set()
        if self._final_dialog_label is not None:
            self._final_dialog_label.configure(
                text="Đang hủy bước hiện tại, chuẩn bị xuất bản "
                     "biên bản hiện có...")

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
            # Streaming thật đang chép: câu VAD chỉ dùng nhận diện
            # người nói/màu sóng âm, không gửi chép lần hai. Nhưng
            # vẫn đệm lại: streaming không trả chữ (lỗi v1.0.69) thì
            # phát lại qua dự phòng, không mất phần đầu buổi.
            self._gemini_utterance_buffer.append(utterance)
            return
        # Ranh giới câu: xét quay lại Gemini nếu đã dự phòng đủ lâu
        # và kiểm tra nhẹ thành công (chạy nền, không chặn câu này).
        self._maybe_probe_gemini_recovery()
        self.transcriber.submit(utterance)

    # ------------------------------------------------------------------
    # Chép lời streaming thật Gemini Live
    # ------------------------------------------------------------------
    def _on_audio_chunk(self, block) -> None:
        streamer = self._gemini_streamer
        if streamer is not None and not self._gemini_fallback:
            streamer.feed(block)
        elif self.recorder.recording and not self._gemini_fallback:
            # Streamer chưa tạo xong (vài trăm ms đầu buổi): đệm
            # khối âm thanh để phát lại, không mất tiếng đầu.
            self._pre_stream_chunks.append(block)

    def _sync_gemini_streamer(self) -> None:
        """Bật/tắt/đổi khóa streamer, áp dụng ngay không mất câu.

        - Tự động: có khóa Gemini là streaming trước (ưu tiên 1).
        - Người dùng tự chọn Groq/Cloudflare trong Cài đặt: tắt
          streaming ngay, câu đã đệm được phát qua đường từng câu,
          không xóa đệm như trước (xóa đệm làm mất câu đang nói).
        - Đổi khóa Gemini giữa buổi: khởi động lại streamer bằng
          khóa mới (trước đây streamer cũ chạy tiếp với khóa cũ,
          đổi trong Cài đặt không có tác dụng).
        """
        preferred = getattr(
            self.settings, "online_preferred_source", "")
        want = (self.recorder.recording
                and self.settings.online_enabled
                and self.settings.stt_mode != "offline"
                and preferred in ("", "gemini_live")
                and bool(online_ai.gemini_mode(self.settings))
                and not self._gemini_fallback)
        key = (self.settings.gemini_api_key or "").strip()
        if self._gemini_streamer is not None and (
                not want or key != self._gemini_streamer_key):
            self._gemini_streamer.stop()
            self._gemini_streamer = None
            self._gemini_streamer_key = ""
            self._set_partial_text("")
            if not want and self.recorder.recording:
                # Chuyển sang Groq/Cloudflare theo lựa chọn: phát
                # lại câu đã đệm để không mất chữ đang nói dở.
                buffered = list(self._gemini_utterance_buffer)
                self._gemini_utterance_buffer.clear()
                for utterance in buffered:
                    self.transcriber.submit(utterance)
        if want and self._gemini_streamer is None:
            self._gemini_started_elapsed = self.recorder.elapsed
            self._gemini_streamer_key = key
            self._gemini_streamer = gemini_live.GeminiLiveStreamer(
                key,
                on_partial=lambda text, start: self.events.put(
                    ("gemini_partial", (text, start))),
                on_final=lambda text, start, end: self.events.put(
                    ("gemini_final", (text, start, end))),
                on_status=lambda text: self.events.put(
                    ("gemini_status", text)),
                on_fallback=lambda reason: self.events.put(
                    ("gemini_fallback", reason)),
                clock=lambda: self.recorder.elapsed,
                on_fallback_audio=lambda utts: self.events.put(
                    ("gemini_fallback_audio", utts)),
            )
            self._gemini_streamer.start()
            for chunk in list(self._pre_stream_chunks):
                self._gemini_streamer.feed(chunk)
            self._pre_stream_chunks.clear()
            self._source_router.manual_select("gemini_live") \
                if preferred == "gemini_live" else None
            self._apply_online_source("gemini_live", "", force=True)
            self._set_online_light("sending")

    def _maybe_probe_gemini_recovery(self) -> None:
        """Gemini đã dự phòng: kiểm tra nhẹ ở nền tại ranh giới câu.

        Chỉ quay lại streaming khi đã ở dự phòng đủ lâu và kiểm tra
        kết nối thành công; không tự bật lại ngay gây nhảy qua lại,
        cũng không mất Gemini hẳn cả buổi vì một lần rớt.
        """
        if not self._gemini_fallback or self._gemini_probe_running:
            return
        if not self.recorder.recording:
            return
        preferred = getattr(
            self.settings, "online_preferred_source", "")
        if preferred not in ("", "gemini_live"):
            return
        if not online_ai.gemini_mode(self.settings):
            return
        candidate = self._source_router.probe_candidate(
            allowed={"gemini_live"})
        if candidate != "gemini_live":
            return
        self._gemini_probe_running = True
        key = self.settings.gemini_api_key

        def probe() -> None:
            try:
                gemini_live.check_gemini_live(key, timeout=5.0)
            except Exception as exc:
                kind = online_ai.error_kind(str(exc))
                self._source_router.record_probe(
                    "gemini_live", False, kind,
                    online_ai.classify_online_error(str(exc)),
                    online_ai.cooldown_for_kind(kind))
            else:
                self._source_router.record_probe("gemini_live", True)
                self.events.put(("gemini_recovered", None))
            finally:
                self._gemini_probe_running = False
        # Khởi động nhanh: đệm khối âm thanh đầu buổi trong lúc
        # streamer Gemini chưa kịp tạo/kết nối, phát lại ngay khi
        # streamer sẵn sàng để không mất tiếng đầu; mốc chờ chữ đầu.
        self._pre_stream_chunks: deque = deque(maxlen=600)
        self._record_started_at = 0.0
        self._first_text_seen = True
        self.microphones: list = []

        threading.Thread(target=probe, daemon=True,
                         name="gemini-recovery-probe").start()

    def _set_partial_text(self, text: str) -> None:
        """Chữ tạm streaming: cập nhật tại chỗ, tối đa ~4 lần/giây.

        Gemini gửi chữ tạm rất dày; vẽ lại từng tin làm dòng chữ
        nhảy liên tục. Chữ trùng bị bỏ, chữ đến quá nhanh được gộp
        và hiện bản mới nhất sau 250ms. Xóa chữ (chốt câu) thì hiện
        ngay. Nhãn luôn chiếm chỗ cố định nên bố cục không nhảy.
        """
        shown_text = (f"🎧 Đang nghe: {tail_text(text, 220)}"
                      if text else "")
        shown = self._partial_gate.offer(
            shown_text, time.monotonic(), force=not text)
        if shown is not None:
            self._set_label(self.partial_label, shown)
        if self._partial_flush_after is None:
            self._partial_flush_after = self.root.after(
                260, self._flush_partial_text)

    def _flush_partial_text(self) -> None:
        self._partial_flush_after = None
        shown = self._partial_gate.flush(time.monotonic())
        if shown is not None:
            self._set_label(self.partial_label, shown)

    def add_bookmark(self) -> None:
        if not self.recorder.recording:
            self.set_status("Chỉ đánh dấu mốc được khi đang ghi âm.")
            return
        segment = Segment(
            start=self.recorder.elapsed, end=self.recorder.elapsed,
            speaker=self.current_speaker, text="Mốc quan trọng", kind="bookmark")
        self._insert_segment(segment)

    def add_note(self) -> None:
        text = normalize_vietnamese_text(self.note_entry.get())
        if not text:
            return
        at = self.recorder.elapsed if self.recorder.recording else (
            self.meeting.duration_sec or 0.0)
        segment = Segment(
            start=at, end=at, speaker=self.current_speaker,
            text=text, kind="note")
        self.note_entry.delete(0, "end")
        self._insert_segment(segment)

    def _transcript_at_bottom(self) -> bool:
        try:
            return is_at_bottom(
                self.transcript_frame._parent_canvas.yview())
        except Exception:
            return True

    def _insert_segment(self, segment: Segment) -> None:
        # Ghi nhận vị trí xem TRƯỚC khi thêm hàng: người dùng đang
        # cuộn lên đọc lại thì không giật xuống cuối mỗi câu mới.
        was_at_bottom = self._transcript_at_bottom()
        _appended = (not self.meeting.segments
                     or segment.start >= self.meeting.segments[-1].start)
        self.meeting.segments.append(segment)
        if not _appended:
            self.meeting.segments.sort(
                key=lambda s: (s.start, s.created_at))
        if segment.kind == "speech":
            self._word_count_cached += len(segment.text.split())
        # Lưu nền: commit SQLite trên luồng giao diện mỗi câu là
        # một cú khựng, nhất là đĩa chậm/máy yếu.
        self._queue_save_segment(segment)
        # Chỉ thêm đúng một hàng, kể cả câu đến lệch thứ tự thời
        # gian (chèn trước hàng kế tiếp). Trước đây câu lệch thứ tự
        # dựng lại toàn bộ danh sách — họp dài hàng trăm câu thì
        # giao diện nhấp nháy và nhảy vị trí rõ rệt.
        index = (len(self.meeting.segments) - 1 if _appended
                 else self.meeting.segments.index(segment))
        if index < self._hidden_segment_count:
            # Câu cũ nằm trong phần đã gập: dữ liệu đã lưu, không
            # tạo hàng; bấm "Xem thêm" sẽ hiện.
            self._hidden_segment_count += 1
            self._update_show_more_button()
            if not getattr(self, "_batching_events", False):
                self.refresh_minutes_panels()
            return
        before = None
        for later in self.meeting.segments[index + 1:]:
            before = self._segment_rows.get(later.id)
            if before is not None:
                break
        self._add_segment_row(segment, before=before)
        self._prune_transcript_rows()
        self._layout_counter.record("segment_row", time.monotonic())
        if was_at_bottom and before is None:
            self._scroll_transcript_to_end()
        if getattr(self, "_batching_events", False):
            return  # vòng poll làm mới biên bản/trạng thái một lần
        self.refresh_minutes_panels()
        self.set_status(
            f"Đã tự lưu lúc {datetime.now().strftime('%H:%M:%S')} · "
            f"{len(self.meeting.speech_segments)} câu · "
            f"{self._word_count_cached} từ")

    # ------------------------------------------------------------------
    # Transcript
    # ------------------------------------------------------------------
    def _rebuild_transcript(self) -> None:
        for child in self.transcript_frame.winfo_children():
            child.destroy()
        self._segment_rows = {}
        self._row_text_labels = {}
        self._show_more_button = None
        self._word_count_cached = self.meeting.word_count
        if not self.meeting.segments:
            self._hidden_segment_count = 0
            ctk.CTkLabel(
                self.transcript_frame,
                text="Chưa có nội dung. Bấm “Bắt đầu ghi âm”, chọn người đang "
                     "nói rồi phát biểu - chữ sẽ hiện tại đây trong lúc họp, "
                     "biên bản bên phải tự cập nhật song song.",
                font=_font(12), text_color=MUTED,
                wraplength=380, justify="left", anchor="w",
            ).pack(fill="x", padx=8, pady=10)
            return
        # Ảo hóa: chỉ dựng hàng cho _row_limit câu mới nhất. Họp dài
        # hàng trăm câu x 6 widget/hàng làm cuộn/vẽ lại nặng dần và
        # toàn bộ giao diện giật; câu cũ gập sau nút "Xem thêm",
        # dữ liệu vẫn đầy đủ trong cuộc họp/biên bản/xuất file.
        visible = self.meeting.segments[-self._row_limit:]
        self._hidden_segment_count = (
            len(self.meeting.segments) - len(visible))
        if self._hidden_segment_count:
            self._update_show_more_button()
        for segment in visible:
            self._add_segment_row(segment)
        self._scroll_transcript_to_end()

    def _update_show_more_button(self) -> None:
        hidden = self._hidden_segment_count
        if hidden <= 0:
            if self._show_more_button is not None:
                try:
                    self._show_more_button.destroy()
                except Exception:
                    pass
                self._show_more_button = None
            return
        text = f"▲ Xem thêm {hidden} câu trước"
        if self._show_more_button is None:
            self._show_more_button = tk.Button(
                self.transcript_frame, text=text,
                font=self._tk_font(11, bold=True), bd=0, relief="flat",
                bg=self._theme_color(ACCENT_SOFT),
                fg=self._theme_color(ACCENT),
                activebackground=self._theme_color(BTN_HOVER),
                command=self._show_more_segments)
            first_row = None
            for segment in self.meeting.segments:
                first_row = self._segment_rows.get(segment.id)
                if first_row is not None:
                    break
            if first_row is not None:
                self._show_more_button.pack(
                    fill="x", padx=4, pady=4, before=first_row)
            else:
                self._show_more_button.pack(fill="x", padx=4, pady=4)
        else:
            try:
                self._show_more_button.configure(text=text)
            except Exception:
                self._show_more_button = None

    def _show_more_segments(self) -> None:
        self._row_limit += 60
        self._rebuild_transcript()

    def _prune_transcript_rows(self) -> None:
        """Gập hàng cũ nhất khi vượt 80 hàng hiện (họp dài)."""
        if len(self._segment_rows) <= 80:
            return
        pruned = 0
        for segment in self.meeting.segments:
            if pruned >= 20 or len(self._segment_rows) <= 60:
                break
            row = self._segment_rows.pop(segment.id, None)
            if row is None:
                continue
            self._row_text_labels.pop(segment.id, None)
            try:
                row.destroy()
            except Exception:
                pass
            pruned += 1
        if pruned:
            self._hidden_segment_count += pruned
            self._update_show_more_button()
            self._layout_counter.record(
                "prune_rows", time.monotonic())

    def _transcript_wrap_width(self) -> int:
        """Bề ngang xuống dòng cho chữ câu, tính một lần lúc tạo hàng.

        Không gắn <Configure> cho từng hàng: họp dài hàng trăm hàng
        cùng nhận sự kiện mỗi lần bố cục đổi là bão vẽ lại. Khi cửa
        sổ đổi kích thước xong, _apply_responsive_scale cập nhật một
        lượt duy nhất.
        """
        # Đang ghi âm: đóng băng bề ngang xuống dòng. Khung chép lời
        # đổi bề ngang vài pixel (thanh cuộn, nhãn trạng thái) làm
        # mỗi hàng mới xuống dòng một kiểu, chiều cao hàng dao động
        # và cả danh sách nhảy. Chỉ tính lại khi không ghi âm.
        if self.recorder.recording and self._frozen_wrap_width:
            return self._frozen_wrap_width
        try:
            width = self.transcript_frame.winfo_width()
        except Exception:
            width = 0
        if width > 200:
            wrap = max(width - (200 if self.compact else 330), 140)
        else:
            wrap = 260 if self.compact else 340
        self._frozen_wrap_width = wrap
        return wrap

    def _theme_color(self, pair) -> str:
        """Màu thật từ cặp (sáng, tối) cho widget Tk thuần."""
        if isinstance(pair, (tuple, list)):
            return pair[1] if self.settings.theme == "dark" else pair[0]
        return pair

    def _tk_font(self, size: int, bold: bool = False):
        # Hàng chép lời/thống kê là widget Tk thuần, không tự nhân
        # tỷ lệ: tk_font_size đã gồm +2 size và sàn 9pt.
        return ("Segoe UI", tk_font_size(size, self.ui_scale),
                "bold" if bold else "normal")

    def _add_segment_row(self, segment: Segment, before=None) -> None:
        # Xóa dòng hướng dẫn trống nếu còn (giữ nút Xem thêm).
        if not self._segment_rows:
            for child in self.transcript_frame.winfo_children():
                if child is not self._show_more_button:
                    child.destroy()
        # Hàng chép lời dùng widget Tk thuần, không dùng
        # CustomTkinter: mỗi widget CTk là một canvas riêng, họp dài
        # hàng trăm câu thành hàng nghìn canvas trên máy yếu — tạo
        # hàng chậm, cuộn giật, giao diện nhấp nháy. Tk thuần nhẹ
        # hơn nhiều lần và vẫn đủ màu người nói/chữ rõ.
        bg = self._theme_color(
            AMBER_BG if segment.kind == "bookmark"
            else ("#EFF6FF", "#17263B") if segment.kind == "note"
            else CARD)
        frame = tk.Frame(self.transcript_frame, bg=bg, bd=0,
                         highlightthickness=0)
        # pack thay grid: trong CTkScrollableFrame, hàng grid thêm
        # dần lúc họp có thể không cập nhật vùng cuộn trên Windows
        # khiến chỉ hàng đầu hiện, phần còn lại trống (ảnh v1.0.77
        # báo 8 câu mà panel chỉ thấy 1 câu). pack luôn xếp nối tiếp;
        # câu lệch thứ tự chèn trước hàng kế tiếp bằng before=.
        if before is not None:
            frame.pack(fill="x", padx=4, pady=2, before=before)
        else:
            frame.pack(fill="x", padx=4, pady=2)
        frame.grid_columnconfigure(1, weight=1)
        speaker_label = (
            "★ MỐC" if segment.kind == "bookmark"
            else "✎ Ghi chú" if segment.kind == "note"
            else segment.speaker
        )
        # Gộp vạch màu + mốc giờ + tên người nói vào MỘT nút: hàng
        # chép lời từ 6 widget xuống 4, tạo hàng nhanh hơn rõ trên
        # máy yếu (đo được ~20ms/câu trước đây, họp dài khựng từng
        # câu). Bấm vào vẫn phát lại từ mốc đó.
        tk.Button(
            frame,
            text=f"{format_clock(segment.start)}\n{speaker_label}",
            font=self._tk_font(10, bold=True), bg=bg, bd=0,
            relief="flat", fg=self._speaker_color(segment.speaker),
            activebackground=self._theme_color(BTN_HOVER),
            anchor="nw", justify="left",
            width=12 if self.compact else 16,
            wraplength=84 if self.compact else 116,
            command=lambda s=segment: self.play_from(s.start),
        ).grid(row=0, column=0, sticky="nw", padx=(4, 6), pady=4)
        confidence = ""
        if segment.confidence is not None and segment.confidence < 0.55:
            confidence = "  ⚠ nghe chưa rõ, nên rà soát"
        _txt = tk.Label(
            frame, text=segment.text + confidence,
            font=self._tk_font(12), bg=bg,
            fg=self._theme_color(TEXT),
            anchor="nw", wraplength=self._transcript_wrap_width(),
            justify="left")
        _txt.grid(row=0, column=1, sticky="nw", pady=6)
        self._row_text_labels[segment.id] = _txt
        tk.Button(
            frame, text="✎", font=self._tk_font(11), bg=bg, bd=0,
            relief="flat", fg=self._theme_color(MUTED),
            activebackground=self._theme_color(BTN_HOVER),
            command=lambda s=segment: self.edit_segment(s),
        ).grid(row=0, column=2, sticky="n", pady=4)
        tk.Button(
            frame, text="✕", font=self._tk_font(11), bg=bg, bd=0,
            relief="flat", fg=RECORD_RED,
            activebackground=self._theme_color(BTN_HOVER),
            command=lambda s=segment: self.delete_segment(s),
        ).grid(row=0, column=3, sticky="n", pady=4)
        self._segment_rows[segment.id] = frame

    def _scroll_transcript_to_end(self) -> None:
        """Cuộn xuống cuối một lần duy nhất, gộp các yêu cầu dồn dập.

        Trước đây mỗi câu hẹn một lần update_idletasks() (ép tính
        lại toàn bộ bố cục hàng trăm hàng) + đặt lại scrollregion +
        nhảy xuống cuối, kể cả khi người dùng đang cuộn lên đọc lại.
        Nay: hủy hẹn cũ, chờ 80ms cho hàng mới ổn định, cuộn một
        lần; việc gọi chỉ xảy ra khi người dùng đang ở cuối.
        """
        if self._scroll_after is not None:
            try:
                self.root.after_cancel(self._scroll_after)
            except Exception:
                pass

        def _go() -> None:
            self._scroll_after = None
            try:
                # Không đặt lại scrollregion bằng bbox("all"): tính
                # hộp bao của hàng trăm hàng mỗi câu là việc nặng và
                # CTkScrollableFrame tự duy trì scrollregion theo
                # khung trong. Chỉ cuộn xuống cuối một lần.
                self._layout_counter.record(
                    "scroll", time.monotonic())
                self.transcript_frame._parent_canvas.yview_moveto(1.0)
            except Exception:
                pass
        try:
            self._scroll_after = self.root.after(80, _go)
        except Exception:
            self._scroll_after = None

    def _replace_segment_row(self, segment: Segment) -> None:
        """Dựng lại đúng hàng vừa sửa, tại chỗ, không động hàng khác."""
        old = self._segment_rows.pop(segment.id, None)
        self._row_text_labels.pop(segment.id, None)
        before = None
        index = self.meeting.segments.index(segment)
        for later in self.meeting.segments[index + 1:]:
            before = self._segment_rows.get(later.id)
            if before is not None:
                break
        if old is not None:
            old.destroy()
        self._add_segment_row(segment, before=before)

    def edit_segment(self, segment: Segment) -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("Sửa nội dung phát biểu")
        _dw, _dh = scaled_dialog_size(620, 360, self.ui_scale, self.screen_width, self.screen_height)
        self._center_dialog(dialog, _dw, _dh)
        dialog.transient(self.root)
        dialog.grab_set()
        ctk.CTkLabel(dialog, text="Người nói", font=_font(12, bold=True)).pack(
            anchor="w", padx=16, pady=(14, 4))
        speaker_entry = ctk.CTkEntry(dialog, fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT)
        _prepare_vietnamese_entry(speaker_entry)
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
            segment.speaker = (normalize_vietnamese_text(
                speaker_entry.get()) or "Chưa xác định")
            segment.text = normalize_vietnamese_text(
                text_box.get("1.0", "end"))
            if segment.speaker not in self.meeting.participants and \
                    segment.speaker != "Chưa xác định":
                self.meeting.participants.append(segment.speaker)
                self.store.save_meeting(self.meeting)
                self._rebuild_participants()
                self._rebuild_speaker_chips()
            self.store.save_segment(
                self.meeting.id, segment, int(segment.start * 100))
            dialog.destroy()
            self._replace_segment_row(segment)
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
        if segment.kind == "speech":
            self._word_count_cached = max(
                0, self._word_count_cached
                - len(segment.text.split()))
        if segment.id not in self._segment_rows \
                and self._hidden_segment_count:
            self._hidden_segment_count -= 1
            self._update_show_more_button()
        self.store.delete_segment(segment.id)
        # Chỉ bỏ đúng hàng bị xóa, giữ nguyên vị trí cuộn của phần
        # còn lại thay vì dựng lại toàn bộ danh sách.
        row = self._segment_rows.pop(segment.id, None)
        self._row_text_labels.pop(segment.id, None)
        if row is not None:
            row.destroy()
        if not self.meeting.segments:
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
        """Người dùng đã gõ sửa trực tiếp vào ô biên bản chưa?

        Hỏi cờ modified của ô chữ trước: chưa ai gõ thì khỏi đọc
        toàn bộ biên bản dài ra so sánh mỗi lần làm mới.
        """
        if not self._last_minutes_rendered:
            return False
        try:
            if not self.minutes_text.edit_modified():
                return False
        except Exception:
            pass
        current = self.minutes_text.get("1.0", "end").strip()
        return current != self._last_minutes_rendered.strip()

    def _set_minutes_text(self, content: str) -> None:
        """Thay nội dung biên bản, giữ nguyên vị trí cuộn và con trỏ.

        Xóa/chèn toàn bộ văn bản làm ô biên bản nhảy về đầu mỗi lần
        cập nhật; giữ yview + vị trí con trỏ để mắt không bị giật.
        Nội dung không đổi thì không động vào ô chữ.
        """
        old = self._last_minutes_rendered
        if content == old:
            return
        self._layout_counter.record("minutes", time.monotonic())
        try:
            yview = self.minutes_text.yview()
            cursor = self.minutes_text.index("insert")
        except Exception:
            yview, cursor = None, None
        # Chỉ thay đoạn thật sự đổi (thường vài dòng cuối): xóa/
        # chèn toàn bộ ô biên bản mỗi câu làm panel phải nhấp nháy
        # và thanh cuộn nhảy, nhất là biên bản dài trên Windows.
        # Ô chữ Tk tự thêm "\n" cuối nên bản đang hiện có thể dài
        # hơn old một ký tự; diff tính trên old là đủ vì đoạn thay
        # nằm trước ký tự cuối đó.
        start, old_end, replacement = diff_span(old, content)
        try:
            if old_end > start:
                self.minutes_text.delete(
                    f"1.0+{start}c", f"1.0+{old_end}c")
            if replacement:
                self.minutes_text.insert(
                    f"1.0+{start}c", replacement)
        except Exception:
            self.minutes_text.delete("1.0", "end")
            self.minutes_text.insert("1.0", content)
        self._last_minutes_rendered = content
        try:
            self.minutes_text.edit_modified(False)
        except Exception:
            pass
        if yview is not None:
            try:
                # Chỉ khôi phục khi vị trí thật sự lệch, tránh ép
                # cuộn (mỗi lần ép là một khung hình giật).
                now_view = self.minutes_text.yview()
                if abs(now_view[0] - yview[0]) > 0.001:
                    self.minutes_text.yview_moveto(yview[0])
                self.minutes_text.mark_set("insert", cursor)
            except Exception:
                pass

    def _set_auto_ai_status(self, text: str) -> None:
        label = getattr(self, "auto_ai_status", None)
        if label is not None:
            self._set_label(label, text)

    def _render_minutes_async(self) -> None:
        """Dựng biên bản theo luật ở luồng nền, kết quả về qua sự kiện."""
        if self._minutes_render_running:
            self._minutes_refresh_pending = True
            return
        self._minutes_render_running = True
        self._minutes_render_count = len(self.meeting.segments)
        snapshot = copy.copy(self.meeting)
        snapshot.segments = list(self.meeting.segments)
        snapshot.participants = list(self.meeting.participants)
        snapshot.agenda = list(self.meeting.agenda)
        meeting_id = self.meeting.id
        organization = self.settings.organization
        place = self.settings.place

        def worker() -> None:
            try:
                content = render_minutes_text(
                    snapshot, organization, place)
            except Exception:
                content = ""
            self.events.put(
                ("minutes_rendered", (meeting_id, content)))

        threading.Thread(target=worker, daemon=True,
                         name="minutes-render").start()

    def refresh_minutes_panels(self, force: bool = False) -> None:
        # Vẽ lại 3 panel phải (dựng lại toàn bộ widget quyết định/
        # thống kê) tối đa ~1 lần/giây trong lúc họp để giao diện
        # không giật khi câu đến dồn dập; vòng poll sẽ vẽ nốt phần
        # đang chờ. force=True (dừng họp, sửa tay...) vẽ ngay.
        now = time.monotonic()
        # Đang ghi âm: biên bản theo luật tối đa 5 giây/lần (bản AI
        # đến qua sự kiện riêng, hiện ngay). Cập nhật mỗi giây chỉ
        # để đổi số phút/số từ làm panel phải vẽ lại liên tục.
        _interval = 5.0 if self.recorder.recording else 1.0
        if not force and now - self._minutes_refresh_at < _interval:
            self._minutes_refresh_pending = True
            return
        self._minutes_refresh_at = now
        self._minutes_refresh_pending = False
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
                elif self.recorder.recording and not force:
                    content = None  # dựng ở luồng nền, xem dưới
                else:
                    content = render_minutes_text(
                        self.meeting, self.settings.organization,
                        self.settings.place)
                if content is None:
                    # Dựng biên bản theo luật ở luồng nền: họp dài
                    # việc này tốn hàng chục-trăm ms, chạy trên luồng
                    # giao diện là đứng hình toàn bộ app mỗi lần mới.
                    self._render_minutes_async()
                elif content.strip() != \
                        self._last_minutes_rendered.strip():
                    self._set_minutes_text(content)
        # Panel Việc cần làm/Thống kê: chỉ dựng lại khi dữ liệu nền
        # thật sự đổi. Trước đây mỗi lần làm mới là phá và dựng lại
        # toàn bộ widget hai panel — họp càng dài càng nhấp nháy.
        # Thời lượng thống kê làm tròn theo 10 giây để không dựng
        # lại chỉ vì đồng hồ chạy.
        duration = (self.recorder.elapsed if self.recorder.recording
                    else self.meeting.duration_sec)
        signature = (
            self.meeting.id,
            len(self.meeting.segments),
            self.meeting.segments[-1].id if self.meeting.segments else "",
            self._word_count_cached,
            tuple(sorted(
                self.store.action_done_map(self.meeting.id).items())),
            int(duration // 10),
        )
        _panel_interval = 15.0 if self.recorder.recording else 5.0
        # Tab Việc làm/Thống kê đang ẩn thì không dựng lại widget
        # của chúng trong lúc họp; mở tab ra vòng poll sẽ vẽ nốt.
        _tab_visible = True
        if self.recorder.recording and not force:
            try:
                _tab_visible = self.tabs.get() != "Biên bản"
            except Exception:
                _tab_visible = True
        if signature != self._panels_signature and _tab_visible and (
                force or now - self._panels_refresh_at
                >= _panel_interval):
            self._panels_signature = signature
            self._panels_refresh_at = now
            self._refresh_actions_panel()
            self._refresh_stats_panel()
        elif signature != self._panels_signature:
            # Đang họp: hai panel phụ tối đa 15 giây dựng lại một lần
            # và chỉ khi tab của chúng đang hiện;
            # vòng poll sẽ vẽ nốt; biên bản chính vẫn cập nhật 1 giây.
            self._minutes_refresh_pending = True

    # ------------------------------------------------------------------
    # Tự viết lại biên bản bằng AI theo thời gian thực
    # ------------------------------------------------------------------
    def _on_auto_minutes_toggled(self) -> None:
        self.settings.auto_rewrite_minutes = bool(
            self.auto_minutes_var.get())
        save_settings(self.settings)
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
        return bool(online_ai.gemini_mode(self.settings))

    def _auto_ai_online_ready(self) -> bool:
        return bool(self.settings.online_enabled
                    and online_ai.priority_chain(self.settings))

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
        # Trần lượt trong app chỉ chặn khi cả chuỗi đều là
        # Groq/Cloudflare; còn Gemini thì vẫn thử Gemini trước.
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
        speech = self.meeting.speech_segments
        segment_count = len(speech)
        # Tăng dần: đã có bản AI của cuộc họp này thì chỉ gửi biên
        # bản hiện tại + câu mới từ lượt trước, không gửi lại toàn bộ.
        covered = self._auto_ai.covered_segments
        current_minutes = (self._auto_ai_text
                           if self._auto_ai_meeting_id == meeting_id
                           else "")
        new_segments = (copy.deepcopy(speech[covered:])
                        if current_minutes and 0 < covered < segment_count
                        else None)
        if not new_segments:
            current_minutes = ""
        self._auto_ai.mark_started(time.time(), segment_count)
        self.ai_running = True
        self._set_auto_ai_status("Đang viết lại biên bản bằng AI...")
        self._set_online_light("sending")
        def worker() -> None:
            try:
                text, _source, _failures = self._rewrite_chain_text(
                    meeting_snapshot,
                    current_minutes=current_minutes,
                    new_segments=new_segments)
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
            tk.Label(
                self.actions_frame, text=text,
                font=self._tk_font(13, bold=True),
                bg=self._theme_color(CARD_ALT),
                fg=self._theme_color(ACCENT),
            ).grid(row=row, column=0, sticky="w", padx=8, pady=(12, 6))
            row += 1

        def bullet(text: str) -> None:
            nonlocal row
            _lbl = tk.Label(
                self.actions_frame, text=f"• {text}",
                font=self._tk_font(12), bg=self._theme_color(CARD_ALT),
                fg=self._theme_color(TEXT),
                wraplength=280, justify="left", anchor="w")
            _lbl.grid(row=row, column=0, sticky="ew", padx=10, pady=2)
            self._bind_wrap(self.actions_frame, _lbl, pad=36)
            row += 1

        heading("✅ Nội dung đã thống nhất / quyết định")
        if live.decisions:
            for decision in live.decisions[-40:]:
                bullet(decision.text)
            if len(live.decisions) > 40:
                bullet(f"… và {len(live.decisions) - 40} quyết định "
                       "trước đó (xem trong biên bản).")
        else:
            bullet("Chưa ghi nhận. Khi cuộc họp nói “thống nhất…”, "
                   "“quyết định…”, nội dung sẽ tự xuất hiện tại đây.")

        heading("📌 Việc cần làm (tự bóc tách)")
        if live.actions:
            for action in live.actions[-40:]:
                action.done = done_map.get(action.key, False)
                detail = action.text
                if action.assignee:
                    detail += f"\n   👤 {action.assignee}"
                if action.deadline:
                    detail += f"   ⏰ {action.deadline}"
                var = ctk.BooleanVar(value=action.done)
                check = tk.Checkbutton(
                    self.actions_frame, text=detail, variable=var,
                    font=self._tk_font(12), anchor="w", justify="left",
                    wraplength=300, bd=0, highlightthickness=0,
                    bg=self._theme_color(CARD_ALT),
                    fg=self._theme_color(TEXT),
                    activebackground=self._theme_color(CARD_ALT),
                    selectcolor=self._theme_color(CARD_ALT),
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
            for item in live.issues[-20:]:
                bullet(item)
        if live.questions:
            heading("❓ Nội dung cần làm rõ")
            for item in live.questions[-20:]:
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
            tk.Label(
                self.stats_frame, text=text,
                font=self._tk_font(13, bold=True),
                bg=self._theme_color(CARD_ALT),
                fg=self._theme_color(ACCENT),
            ).grid(row=row, column=0, sticky="w", padx=8, pady=(12, 6))
            row += 1

        def line(text: str) -> None:
            nonlocal row
            _lbl = tk.Label(
                self.stats_frame, text=text, font=self._tk_font(12),
                bg=self._theme_color(CARD_ALT),
                fg=self._theme_color(TEXT),
                wraplength=280, justify="left", anchor="w")
            _lbl.grid(row=row, column=0, sticky="ew", padx=10, pady=2)
            self._bind_wrap(self.stats_frame, _lbl, pad=36)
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
        self._rewrite_with_chain()

    def _rewrite_with_chain(self) -> None:
        """Viết lại theo chuỗi ưu tiên Gemini -> Groq -> Cloudflare."""
        if not self._auto_ai_online_ready():
            messagebox.showinfo(
                "Chưa bật AI online miễn phí",
                "Chưa có khóa/mã API nào hoặc AI online đang tắt. "
                "Vào Cài đặt mục 1 nhập khóa Gemini riêng của bạn "
                "(ưu tiên 1), khóa Groq (ưu tiên 2) hoặc kiểm tra "
                "mã Cloudflare (ưu tiên 3). Chưa có mạng thì biên "
                "bản theo luật ở "
                "cột phải vẫn dùng và xuất Word được.")
            self.open_settings()
            return
        self._run_rewrite_worker()

    # Tên cũ giữ để tương thích, đều đi chuỗi ưu tiên.
    def _rewrite_with_groq(self) -> None:
        self._rewrite_with_chain()

    def _rewrite_with_gemini(self) -> None:
        self._rewrite_with_chain()

    def _run_rewrite_worker(self) -> None:
        self.ai_cancel = threading.Event()
        self.ai_running = True
        self.ai_button.configure(state="disabled")
        self._open_ai_progress(
            "Đang viết lại biên bản theo thứ tự ưu tiên "
            "Gemini -> Groq -> Cloudflare...")
        meeting = copy.deepcopy(self.meeting)
        cancel = self.ai_cancel

        def progress(done, total, message):
            self.events.put(("ai_progress", (done, total, message)))

        def worker() -> None:
            try:
                text, _source, _failures = self._rewrite_chain_text(
                    meeting, cancel=cancel, progress=progress)
                self.events.put(("ai_done", text))
            except online_ai.RewriteCancelled:
                self.events.put(("ai_cancelled", None))
            except Exception as exc:
                self.events.put(
                    ("ai_error",
                     f"Viết lại bằng AI online chưa được: {exc}\n\n"
                     "Biên bản trực tiếp theo luật ở cột phải vẫn nguyên "
                     "vẹn, xuất Word được ngay."))

        threading.Thread(target=worker, daemon=True).start()

    def _open_ai_progress(self, note: str = "") -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("AI đang viết lại biên bản")
        _dw, _dh = scaled_dialog_size(520, 210, self.ui_scale, self.screen_width, self.screen_height)
        self._center_dialog(dialog, _dw, _dh)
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
            self._finalize_cancel_button = None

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
        """Kiểm tra theo chuỗi ưu tiên Gemini -> Groq -> Cloudflare
        bằng giá trị đang nhập trong Cài đặt (kể cả chưa Lưu).

        Nguồn đầu lỗi thì thử nguồn kế tiếp và báo rõ nguồn nào dùng
        được, nguồn nào lỗi vì sao. Không hiện khóa trong thông báo.
        """
        attempts = []
        if (gemini_key or "").strip():
            attempts.append(("gemini_live", (gemini_key or "").strip(),
                             ""))
        if (groq_key or "").strip():
            attempts.append(("groq", (groq_key or "").strip(),
                             online_ai.GROQ_BASE))
        if (proxy_token or "").strip():
            url = (proxy_url or "").strip() or self.settings.proxy_url
            attempts.append(("cloudflare", (proxy_token or "").strip(),
                             url.rstrip("/") + "/v1"))
        if not attempts:
            self.events.put((
                "groq_status",
                "Chưa có khóa/mã nào để kiểm tra. Nhập khóa Gemini "
                "riêng của bạn (ưu tiên 1), khóa Groq (ưu tiên 2) "
                "hoặc mã Cloudflare (ưu tiên 3) rồi kiểm tra lại."))
            return
        self.events.put((
            "groq_status",
            "Đang kiểm tra theo thứ tự ưu tiên "
            "Gemini -> Groq -> Cloudflare..."))

        def worker() -> None:
            failures = []
            for src, key, base_url in attempts:
                label = (online_ai.gemini_label(SimpleNamespace(
                    gemini_api_key=key, proxy_token=proxy_token))
                    if src == "gemini_live"
                    else online_ai.ONLINE_SOURCE_LABELS[src])
                try:
                    if src == "gemini_live":
                        model = gemini_live.check_gemini_live(key)
                        detail = f"mô hình {model}, chữ hiện ngay khi nói"
                        usage = online_ai.usage_summary(src)
                    else:
                        models, rate = online_ai.check_online(
                            key, base_url=base_url,
                            client_id=self.settings.client_id)
                        detail = (
                            "mô hình chép lời/viết lại "
                            + ("đều có" if (
                                self.settings.groq_stt_model in models
                                and self.settings.groq_chat_model
                                in models) else "chưa thấy đủ")
                            + " trong gói Free")
                        usage = online_ai.usage_summary(
                            src, rate if src == "groq" else None)
                except Exception as exc:
                    failures.append(
                        f"{label}: {online_ai.classify_online_error(str(exc), getattr(exc, 'status', 0))}")
                    continue
                self.events.put(("online_source", (
                    src, "; ".join(failures))))
                prefix = (f"{'; '.join(failures)} · đã chuyển dự phòng. "
                          if failures else "")
                self.events.put((
                    "groq_status",
                    f"{prefix}Kết nối {label} thành công ({detail}). "
                    + usage))
                return
            self.events.put((
                "groq_status",
                "Kiểm tra chuỗi ưu tiên chưa được: "
                + "; ".join(failures)
                + ". App vẫn chép offline và dùng biên bản theo luật."))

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
        self._center_dialog(dialog, _dw, _dh)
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
                 "này (mã hóa). Thứ tự ưu tiên Gemini -> Groq -> "
                 "Cloudflare nên khóa Groq sẽ được dùng trước máy chủ "
                 "chung đang bận.\n\n"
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
            self.settings.online_preferred_source = "groq"
            self.settings.use_personal_api = True
            # Không xóa địa chỉ/mã máy chủ chung: chuyển lại nguồn
            # Cloudflare trong Cài đặt là dùng ngay.
            self.settings.online_enabled = True
            save_settings(self.settings)
            # Đang ghi âm thì chuyển ngay sang khóa cá nhân.
            self.transcriber.update_online_config(self._online_config())
            self._refresh_mode_badge()
            self.set_status(
                "Đã lưu khóa Groq cá nhân. Thứ tự ưu tiên "
                "Gemini -> Groq -> Cloudflare được áp dụng ngay.")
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

    def _maybe_show_gemini_key_prompt(self) -> None:
        """Hộp nhắc nhập khóa Gemini riêng, chỉ hiện một lần.

        Mỗi người dùng khóa Gemini riêng lưu trên máy của họ.
        Bấm "Để sau" (hoặc đóng hộp) thì ghi nhớ và không nhắc
        lại; chưa có khóa app vẫn dùng Groq -> Cloudflare ->
        offline bình thường.
        """
        from .settings import should_prompt_gemini_key

        if self._gemini_key_dialog is not None:
            return
        if not should_prompt_gemini_key(self.settings):
            return
        if self.recorder.recording:
            self.root.after(5000, self._maybe_show_gemini_key_prompt)
            return
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("Nhập khóa Gemini riêng của bạn (miễn phí)")
        _dw, _dh = scaled_dialog_size(
            560, 470, self.ui_scale, self.screen_width,
            self.screen_height)
        self._center_dialog(dialog, _dw, _dh)
        dialog.transient(self.root)
        self._gemini_key_dialog = dialog

        def dismiss() -> None:
            # Để sau: nhớ lựa chọn, không nhắc lại nữa.
            self.settings.gemini_prompt_dismissed = True
            save_settings(self.settings)
            self._gemini_key_dialog = None
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", dismiss)
        ctk.CTkLabel(
            dialog, text="Chép lời nhanh nhất bằng khóa Gemini riêng",
            font=_font(15, bold=True), text_color=TEXT,
        ).pack(padx=20, pady=(18, 6), anchor="w")
        ctk.CTkLabel(
            dialog,
            text="Gemini là nguồn ưu tiên 1: chữ hiện dần ngay khi "
                 "đang nói và viết lại biên bản tốt nhất. Mỗi người "
                 "dùng khóa Gemini riêng của mình, khóa chỉ lưu mã "
                 "hóa trên máy này, không gửi lên máy chủ chung.\n\n"
                 "Tạo khóa miễn phí (không cần thẻ thanh toán):\n"
                 "1. Bấm nút mở Google AI Studio, đăng nhập Google.\n"
                 "2. Bấm Create API key, bấm Copy để sao chép khóa.\n"
                 "3. Quay lại đây, dán khóa vào ô dưới và bấm Lưu.\n\n"
                 "Chưa muốn nhập cũng không sao: bấm \u201cĐể sau\u201d, "
                 "app vẫn dùng Groq -> Cloudflare -> offline và "
                 "không nhắc lại nữa. Nhập sau trong Cài đặt mục 1.",
            font=_font(12), text_color=MUTED,
            wraplength=510, justify="left",
        ).pack(padx=20, anchor="w")

        def open_keys_page() -> None:
            import webbrowser

            webbrowser.open("https://aistudio.google.com/apikey")

        ctk.CTkButton(
            dialog, text="🌐 Mở Google AI Studio tạo khóa miễn phí",
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=open_keys_page,
        ).pack(padx=20, pady=(14, 8), anchor="w")
        key_entry = ctk.CTkEntry(
            dialog, fg_color=CARD_ALT, border_color=BORDER,
            text_color=TEXT,
            placeholder_text="Dán khóa API Gemini của bạn vào đây",
            show="•", width=510)
        key_entry.pack(padx=20, anchor="w")
        status = ctk.CTkLabel(
            dialog, text="", font=_font(11), text_color=RECORD_RED,
            wraplength=510, justify="left")
        status.pack(padx=20, pady=(6, 0), anchor="w")

        def save_key() -> None:
            key = key_entry.get().strip()
            if not key:
                status.configure(
                    text="Hãy dán khóa Gemini của bạn vào ô trên, "
                         "hoặc bấm Để sau.")
                return
            self.settings.gemini_api_key = key
            self.settings.ai_enabled = True
            self.settings.gemini_prompt_dismissed = True
            self.settings.online_enabled = True
            save_settings(self.settings)
            self._gemini_key_dialog = None
            dialog.destroy()
            self._refresh_mode_badge()
            self.set_status(
                "Đã lưu khóa Gemini riêng trên máy này. Thứ tự ưu "
                "tiên Gemini -> Groq -> Cloudflare được áp dụng ngay.")

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=20, pady=(14, 18))
        ctk.CTkButton(
            buttons, text="Lưu khóa và dùng ngay",
            command=save_key).pack(side="right")
        ctk.CTkButton(
            buttons, text="Để sau", fg_color=BTN_SOFT,
            hover_color=BTN_HOVER, text_color=TEXT,
            command=dismiss).pack(side="right", padx=(0, 8))
        key_entry.focus_set()


    def open_settings(self) -> None:
        """Cài đặt accordion gọn: mỗi lần chỉ mở một mục.

        1 Nguồn chép lời online (ưu tiên 1/2/3 dạng tab) · 2 Chép
        lời offline · 3 Biên bản tự động · 4 Âm thanh/micro · 5 Khác
        · Nâng cao. Bấm tiêu đề mục nào thì mục đó bung ra, mục đang
        mở tự gập lại; không mất cài đặt nào của bản cũ.
        """
        dialog = ctk.CTkToplevel(self.root)
        dialog.configure(fg_color=BG)
        dialog.title("Cài đặt")
        _dw, _dh = scaled_dialog_size(
            680, 700, self.ui_scale, self.screen_width, self.screen_height)
        self._center_dialog(dialog, _dw, _dh)
        dialog.transient(self.root)
        dialog.grab_set()
        body = ctk.CTkScrollableFrame(dialog, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=(10, 6))
        body.grid_columnconfigure(0, weight=1)
        settings = self.settings

        head = ctk.CTkFrame(body, fg_color="transparent")
        head.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(head, text="", image=_mic_image("idle", 34),
                     width=40).pack(side="left")
        head_text = ctk.CTkFrame(head, fg_color="transparent")
        head_text.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            head_text, text="Cài đặt",
            font=_font(17, bold=True), text_color=TEXT,
        ).pack(anchor="w")
        ctk.CTkLabel(
            head_text,
            text="Bấm một mục để mở; chỉ cần chỉnh mục 1 là dùng được.",
            font=_font(11), text_color=MUTED).pack(anchor="w")
        # Thẻ tóm tắt trạng thái: nhìn một lượt biết đang chạy thế nào.
        summary = ctk.CTkFrame(
            body, fg_color=ACCENT_SOFT, corner_radius=12,
            border_width=1, border_color=BORDER)
        summary.pack(fill="x", pady=(0, 10))
        _key_state = ("Mỗi người dùng khóa Gemini riêng của mình: đã nhập"
                      if settings.gemini_api_key else
                      "Mỗi người dùng khóa Gemini riêng của mình: chưa nhập")
        _model_state = ("mô hình tự động" if gemini_models.is_auto(
            settings.gemini_model) else settings.gemini_model)
        ctk.CTkLabel(
            summary,
            text=("Ưu tiên  Gemini → Groq → Cloudflare → offline    ·    "
                  f"{_key_state}    ·    {_model_state}"),
            font=_font(11, bold=True), text_color=TEXT,
            wraplength=590, justify="left").pack(
                anchor="w", padx=12, pady=8)

        # Accordion: một mục mở tại một thời điểm (kể cả Nâng cao).
        # Nội dung mục gập chỉ ẩn đi, widget/giá trị vẫn nguyên để
        # Lưu đọc đủ mọi cài đặt như trước.
        accordion = AccordionState(
            keys=("sec1", "sec2", "sec3", "sec4", "sec5", "advanced"),
            open_key="sec1")
        section_parts = {}
        # Tham chiếu để kiểm thử/tương tác accordion mà không dò
        # cây widget; không ảnh hưởng vận hành.
        self._settings_accordion = accordion
        self._settings_section_parts = section_parts

        def refresh_accordion() -> None:
            for key, parts in section_parts.items():
                opened = accordion.is_open(key)
                if opened:
                    parts["content"].pack(
                        fill="x", padx=14, pady=(2, 12))
                else:
                    parts["content"].pack_forget()
                parts["chevron"].configure(text="▾" if opened else "▸")
                parts["header"].configure(
                    fg_color=ACCENT_SOFT if opened else "transparent")

        def toggle_section(key: str) -> None:
            accordion.toggle(key)
            refresh_accordion()

        def section(number, title: str, subtitle: str, key: str):
            frame = ctk.CTkFrame(
                body, fg_color=CARD, corner_radius=12,
                border_width=1, border_color=BORDER)
            frame.pack(fill="x", pady=(0, 8))
            header = ctk.CTkFrame(
                frame, fg_color="transparent", corner_radius=10,
                cursor="hand2")
            header.pack(fill="x", padx=6, pady=6)
            badge = ctk.CTkLabel(
                header, text=str(number), width=26, height=26,
                corner_radius=13, fg_color=ACCENT, text_color="white",
                font=_font(12, bold=True), cursor="hand2")
            badge.pack(side="left", padx=(6, 0), pady=4)
            # Tiêu đề là nút bấm thật: bấm vào chữ luôn bung/gập,
            # không phụ thuộc sự kiện chuột truyền qua canvas nội
            # bộ của CustomTkinter.
            title_label = ctk.CTkButton(
                header, text=title, font=_font(14, bold=True),
                text_color=TEXT, anchor="w", height=34,
                fg_color="transparent", hover_color=ACCENT_SOFT,
                command=lambda k=key: toggle_section(k))
            title_label.pack(
                side="left", fill="x", expand=True, padx=(8, 0))
            chevron = ctk.CTkLabel(
                header, text="▸", width=28, font=_font(14, bold=True),
                text_color=MUTED, cursor="hand2")
            chevron.pack(side="right", padx=(0, 6))
            for widget in (header, badge, chevron):
                widget.bind(
                    "<Button-1>",
                    lambda _e, k=key: toggle_section(k))
            inner = ctk.CTkFrame(frame, fg_color="transparent")
            if subtitle:
                ctk.CTkLabel(
                    inner, text=subtitle, font=_font(11),
                    text_color=MUTED, wraplength=580,
                    justify="left").pack(anchor="w", pady=(2, 2))
            section_parts[key] = {
                "header": header, "content": inner,
                "chevron": chevron, "title": title_label}
            if accordion.is_open(key):
                inner.pack(fill="x", padx=14, pady=(2, 12))
                chevron.configure(text="▾")
                header.configure(fg_color=ACCENT_SOFT)
            return inner

        def field(parent, label_text, hint, value="",
                  placeholder="", show=None, secret=False):
            ctk.CTkLabel(
                parent, text=label_text, font=_font(12, bold=True),
                text_color=TEXT).pack(anchor="w", pady=(7, 2))
            if secret:
                # Khóa luôn che bằng dấu chấm mặc định; nút mắt chỉ
                # hiện khi người dùng chủ động bấm, bấm lại là ẩn.
                row = ctk.CTkFrame(parent, fg_color="transparent")
                row.pack(fill="x")
                widget = ctk.CTkEntry(
                    row, fg_color=CARD_ALT, border_color=BORDER,
                    text_color=TEXT, placeholder_text=placeholder,
                    show="•")
                _prepare_vietnamese_entry(widget)
                widget.pack(side="left", fill="x", expand=True)
                shown = {"value": False}

                def toggle_secret():
                    shown["value"] = not shown["value"]
                    widget.configure(
                        show="" if shown["value"] else "•")
                    eye.configure(
                        text="🙈 Ẩn" if shown["value"] else "👁 Hiện")

                eye = ctk.CTkButton(
                    row, text="👁 Hiện", width=76,
                    fg_color=BTN_SOFT, hover_color=BTN_HOVER,
                    text_color=TEXT, command=toggle_secret)
                eye.pack(side="right", padx=(6, 0))
            else:
                widget = ctk.CTkEntry(
                    parent, fg_color=CARD_ALT, border_color=BORDER,
                    text_color=TEXT, placeholder_text=placeholder,
                    show=show)
                _prepare_vietnamese_entry(widget)
                widget.pack(fill="x")
            if value:
                widget.insert(0, value)
            if hint:
                ctk.CTkLabel(
                    parent, text=hint, font=_font(11), text_color=MUTED,
                    wraplength=580, justify="left").pack(
                        anchor="w", pady=(2, 0))
            return widget

        def switch(parent, text, hint, value):
            var = ctk.BooleanVar(value=value)
            ctk.CTkSwitch(
                parent, text=text, variable=var, font=_font(12, bold=True),
                progress_color=ACCENT, text_color=TEXT,
            ).pack(anchor="w", pady=(8, 1))
            if hint:
                ctk.CTkLabel(
                    parent, text=hint, font=_font(11), text_color=MUTED,
                    wraplength=580, justify="left").pack(anchor="w")
            return var

        def option(parent, label_text, hint, labels: dict, current: str):
            ctk.CTkLabel(
                parent, text=label_text, font=_font(12, bold=True),
                text_color=TEXT).pack(anchor="w", pady=(7, 2))
            var = ctk.StringVar(
                value=labels.get(current, next(iter(labels.values()))))
            ctk.CTkOptionMenu(
                parent, fg_color=BTN_SOFT, button_color=ACCENT,
                button_hover_color=ACCENT_HOVER, text_color=TEXT,
                dropdown_fg_color=CARD, dropdown_text_color=TEXT,
                dropdown_hover_color=BTN_HOVER,
                values=list(labels.values()), variable=var,
                font=_font(12)).pack(fill="x")
            if hint:
                ctk.CTkLabel(
                    parent, text=hint, font=_font(11), text_color=MUTED,
                    wraplength=580, justify="left").pack(
                        anchor="w", pady=(2, 0))
            return var

        def chosen(labels: dict, var, fallback: str) -> str:
            return next((key for key, value in labels.items()
                         if value == var.get()), fallback)

        # ---------- 1. Nguồn chép lời online ----------
        sec1 = section(
            1, "Nguồn chép lời online (miễn phí)",
            "Lỗi tự lùi nguồn sau, không nhảy qua lại. Bấm tab ưu "
            "tiên 1/2/3 để xem/sửa nguồn đó, Lưu để dùng trước.",
            key="sec1")
        online_var = switch(
            sec1, "Bật chép lời online khi có Wi-Fi",
            "Tắt khi họp nhạy cảm: chép hoàn toàn trên máy này.",
            settings.online_enabled)
        source_var = ctk.StringVar(
            value=online_ai.online_source_of(settings))
        source_cards = {
            "gemini_live": (
                "1 · Gemini",
                "Ưu tiên 1 · Gemini Transcribe Live (streaming thật) "
                "— chữ hiện dần khi đang nói. Cần khóa riêng bên dưới."),
            "groq": (
                "2 · Groq",
                "Ưu tiên 2 · Groq (khóa cá nhân) — dự phòng khi "
                "Gemini lỗi/hết hạn mức."),
            "cloudflare": (
                "3 · Cloudflare",
                "Ưu tiên 3 · Cloudflare Workers AI (máy chủ chung) "
                "— đã điền sẵn, không cần chỉnh."),
        }
        # Tab ưu tiên 1/2/3 gọn một hàng: bấm tab nào chỉ bung
        # trường của nguồn đó trong vùng dưới; hai nguồn còn lại
        # gập lại nhưng giá trị đã nhập vẫn giữ nguyên khi Lưu.
        source_tabs = ctk.CTkFrame(
            sec1, fg_color=CARD_ALT, corner_radius=10,
            border_width=1, border_color=BORDER)
        source_tabs.pack(fill="x", pady=(10, 0))
        for column in range(3):
            source_tabs.grid_columnconfigure(column, weight=1)
        source_tab_buttons = {}

        def select_source(key: str) -> None:
            source_var.set(key)
            refresh_source()

        for column, (key, (tab_text, _desc)) in enumerate(
                source_cards.items()):
            button = ctk.CTkButton(
                source_tabs, text=tab_text, height=36,
                font=_font(12, bold=True), corner_radius=8,
                fg_color="transparent", hover_color=BTN_HOVER,
                text_color=TEXT,
                command=lambda k=key: select_source(k))
            button.grid(row=0, column=column, sticky="ew",
                        padx=4, pady=4)
            source_tab_buttons[key] = button
        source_body = ctk.CTkFrame(
            sec1, fg_color=CARD_ALT, corner_radius=10,
            border_width=1, border_color=BORDER)
        source_body.pack(fill="x", pady=(6, 0))
        source_desc_label = ctk.CTkLabel(
            source_body, text="", font=_font(11), text_color=MUTED,
            wraplength=560, justify="left")
        source_desc_label.pack(anchor="w", padx=12, pady=(10, 2))
        source_frames = {}
        self._settings_source_tabs = source_tab_buttons
        self._settings_source_frames = source_frames
        self._settings_source_var = source_var
        for key in source_cards:
            holder = ctk.CTkFrame(source_body, fg_color="transparent")
            source_frames[key] = holder

        groq_key_entry = field(
            source_frames["groq"], "Khóa API Groq cá nhân",
            "Tạo khóa miễn phí tại console.groq.com/keys.",
            settings.groq_api_key, "Dán khóa Groq miễn phí (gsk_...)",
            secret=True)
        proxy_url_entry = field(
            source_frames["cloudflare"], "Địa chỉ máy chủ chung",
            "Chỉ sửa khi được cấp địa chỉ mới.", settings.proxy_url,
            "https://tro-ly-bien-ban-hop.<tên>.workers.dev")
        proxy_token_entry = field(
            source_frames["cloudflare"], "Mã truy cập chung",
            "Chỉ sửa khi được cấp mã mới.", settings.proxy_token,
            "Mã do người quản trị máy chủ cấp", secret=True)
        ctk.CTkLabel(
            source_frames["gemini_live"],
            text="Tạo khóa miễn phí tại aistudio.google.com/apikey. "
                 "Họp nhạy cảm cân nhắc: dữ liệu gói miễn phí có thể "
                 "được Google dùng cải thiện sản phẩm.",
            font=_font(11), text_color=MUTED, wraplength=540,
            justify="left").pack(anchor="w", pady=(4, 0))
        log_path = gemini_live.debug_log_path()
        ctk.CTkLabel(
            source_frames["gemini_live"],
            text=f"Nhật ký chẩn đoán: {log_path}",
            font=_font(11), text_color=MUTED, wraplength=540,
            justify="left").pack(anchor="w", pady=(4, 4))
        ctk.CTkButton(
            source_frames["gemini_live"],
            text="Sao chép đường dẫn nhật ký", width=220,
            fg_color=BTN_SOFT, hover_color=BTN_HOVER, text_color=TEXT,
            command=lambda: (dialog.clipboard_clear(),
                             dialog.clipboard_append(log_path)),
        ).pack(anchor="w", pady=(0, 4))

        def refresh_source() -> None:
            selected = source_var.get()
            visible = online_ai.source_fields_visible(selected)
            for name, holder in source_frames.items():
                if visible[name]:
                    holder.pack(fill="x", padx=12, pady=(0, 10))
                else:
                    holder.pack_forget()
            for name, button in source_tab_buttons.items():
                active = name == selected
                button.configure(
                    fg_color=ACCENT if active else "transparent",
                    hover_color=ACCENT_HOVER if active else BTN_HOVER,
                    text_color="white" if active else TEXT)
            source_desc_label.configure(
                text=source_cards.get(selected, ("", ""))[1])
            if self.groq_status_label is not None:
                try:
                    self.groq_status_label.configure(
                        text=online_ai.usage_summary(selected))
                except Exception:
                    pass

        gemini_key_entry = field(
            source_frames["gemini_live"], "Khóa API Gemini riêng của bạn",
            "Dùng cho chép lời + viết lại biên bản. Chỉ lưu mã hóa "
            "trên máy này; để trống thì dùng Groq → Cloudflare.",
            settings.gemini_api_key, "Dán khóa API Gemini miễn phí",
            secret=True)
        model_mode_labels = {
            "auto": "Tự động (khuyên dùng): chọn mô hình Flash "
                    "miễn phí tốt nhất",
            "manual": "Tự nhập tên mô hình",
        }
        model_mode_var = option(
            source_frames["gemini_live"], "Mô hình Gemini viết lại biên bản",
            "Lỗi tự lùi mô hình kế tiếp, không phải sửa tay.",
            model_mode_labels,
            "auto" if gemini_models.is_auto(settings.gemini_model)
            else "manual")
        model_entry = field(
            source_frames["gemini_live"], "Tên mô hình (chỉ khi tự nhập)",
            gemini_models.resolved_label(settings),
            "" if gemini_models.is_auto(settings.gemini_model)
            else settings.gemini_model, "Ví dụ: gemini-2.5-flash")

        def refresh_model_mode(*_args) -> None:
            auto = chosen(model_mode_labels, model_mode_var,
                          "auto") == "auto"
            model_entry.configure(
                state="disabled" if auto else "normal")

        model_mode_var.trace_add("write", refresh_model_mode)
        refresh_model_mode()
        stt_labels = {
            "auto": "Tự động: online khi có Wi-Fi, lỗi tự về offline",
            "offline": "Luôn offline trên máy (riêng tư nhất)",
            "online": "Ưu tiên online (vẫn tự về offline khi lỗi)",
        }
        stt_var = option(
            sec1, "Cách chép lời khi ghi âm",
            "Để Tự động là hợp lý nhất cho hầu hết cuộc họp.",
            stt_labels, settings.stt_mode)
        ctk.CTkButton(
            sec1, text="🔍 Kiểm tra kết nối online", height=40,
            font=_font(13, bold=True), fg_color=ACCENT,
            hover_color=ACCENT_HOVER, text_color="white",
            command=lambda: self._check_groq(
                source_var.get(), groq_key_entry.get(),
                proxy_url_entry.get(), proxy_token_entry.get(),
                gemini_key_entry.get()),
        ).pack(fill="x", pady=(14, 6))
        self.groq_status_label = ctk.CTkLabel(
            sec1,
            text=online_ai.usage_summary(
                online_ai.online_source_of(settings)),
            font=_font(11), text_color=MUTED, wraplength=580,
            justify="left")
        self.groq_status_label.pack(anchor="w")
        refresh_source()

        # ---------- 2. Chép lời offline ----------
        sec2 = section(
            2, "Chép lời offline (trên máy này)",
            "Khi không có mạng hoặc họp nhạy cảm.", key="sec2")
        model_labels = {name: name for name in MODELS}
        model_var = option(
            sec2, "Mô hình chép lời offline",
            "large-v3-turbo chính xác nhất (tải một lần ~1,6 GB).",
            model_labels, settings.model)
        quality_var = option(
            sec2, "Chất lượng chép trực tiếp",
            "Cân bằng khuyên dùng cho máy yếu.", QUALITY_LABELS,
            settings.quality)
        final_var = switch(
            sec2, "Chép lại chính xác cuối buổi",
            "Chốt họp: chép lại chính xác nhất → AI viết biên bản "
            "→ xuất Word sau cùng.",
            settings.auto_final_transcribe)
        diar_var = switch(
            sec2, "Tự nhận diện người phát biểu (mỗi người một màu)",
            "Bấm thẻ tên khi người đó nói để app học tên thật.",
            settings.auto_diarization)

        # ---------- 3. Biên bản tự động ----------
        sec3 = section(
            3, "Biên bản tự động & xuất Word", "", key="sec3")
        auto_rewrite_var = switch(
            sec3, "Tự viết lại biên bản bằng AI khi đang họp",
            "Bạn sửa tay thì AI tạm dừng, không ghi đè.",
            settings.auto_rewrite_minutes)
        auto_export_var = switch(
            sec3, "Tự xuất Word khi kết thúc cuộc họp",
            "Xuất vào Documents/BienBanHop sau khi hoàn chỉnh.",
            settings.auto_export_word)
        template_labels = {
            key: value["label"] for key, value in TEMPLATES.items()}
        template_var = option(
            sec3, "Mẫu biên bản mặc định",
            "", template_labels, settings.template)
        org_entry = field(
            sec3, "Tên cơ quan (in trên biên bản Word)",
            "", settings.organization)
        place_entry = field(
            sec3, "Địa danh ký biên bản",
            "", settings.place)
        chair_entry = field(
            sec3, "Chủ trì mặc định",
            "", settings.default_chair)
        secretary_entry = field(
            sec3, "Thư ký mặc định",
            "", settings.default_secretary)

        # ---------- 4. Âm thanh / micro ----------
        sec4 = section(
            4, "Âm thanh / micro",
            "Nói gần micro quan trọng nhất cho độ chính xác.",
            key="sec4")
        self.microphones = list_input_devices()
        mic_names = ["Micro mặc định"] + [
            d["name"] for d in self.microphones]
        mic_labels = {name: name for name in mic_names}
        mic_var = option(
            sec4, "Micro ghi âm",
            "Đổi micro giữa buổi cần dừng ghi rồi bắt đầu lại.",
            mic_labels,
            settings.microphone if settings.microphone in mic_names
            else "Micro mặc định")

        # ---------- 5. Khác ----------
        sec5 = section(5, "Khác", "", key="sec5")
        theme_labels = {"light": "Sáng", "dark": "Tối",
                        "system": "Theo hệ thống"}
        theme_var = option(
            sec5, "Giao diện sáng / tối",
            "", theme_labels, settings.theme)
        # Cỡ giao diện/chữ tự chỉnh: nhân vào tỷ lệ tự thích ứng
        # theo màn hình (10-32 inch). Mặc định Vừa 100% đã gồm chữ
        # lớn hơn 2 size; màn hình nhỏ chọn Nhỏ cho thoáng, mắt kém
        # hoặc màn hình lớn ngồi xa chọn Lớn/Rất lớn.
        ui_scale_labels = {
            "0.85": "Nhỏ — 85% (gọn, thấy nhiều nội dung)",
            "1.0": "Vừa — 100% (mặc định, chữ đã lớn hơn 2 size)",
            "1.15": "Lớn — 115% (chữ to, dễ đọc)",
            "1.3": "Rất lớn — 130% (mắt kém, ngồi xa màn hình)",
        }
        ui_scale_var = option(
            sec5, "Cỡ giao diện / cỡ chữ",
            "Áp dụng ngay khi bấm Lưu (đang ghi thì khi dừng ghi).",
            ui_scale_labels,
            str(clamp_user_ui_scale(settings.ui_scale)))
        update_var = switch(
            sec5, "Tự kiểm tra bản cập nhật khi mở app",
            "Có bản mới sẽ hỏi trước, không tự cài.",
            settings.auto_check_update)
        error_log_var = switch(
            sec5, "Gửi log lỗi ẩn danh để cải thiện phần mềm",
            "Chỉ gửi phiên bản, Windows và dòng code lỗi đã lọc. "
            "Không gửi nội dung họp, tên người hay khóa API.",
            settings.send_error_logs)

        # ---------- Nâng cao (accordion, gập mặc định) ----------
        adv_inner = section(
            "＋", "Nâng cao (ít khi cần chỉnh)", "", key="advanced")
        provider_labels = {
            "auto": "Chuỗi ưu tiên Gemini -> Groq -> Cloudflare (khuyên dùng)",
            "groq": "Chuỗi ưu tiên Gemini -> Groq -> Cloudflare",
            "gemini": "Chuỗi ưu tiên Gemini -> Groq -> Cloudflare",
        }
        provider_var = option(
            adv_inner, "AI viết lại biên bản dùng nguồn nào",
            "",
            provider_labels, settings.ai_provider)
        device_var = option(
            adv_inner, "Thiết bị chép offline",
            "GPU chỉ khi có card NVIDIA + driver phù hợp.",
            DEVICE_LABELS, settings.device)
        groq_stt_entry = field(
            adv_inner, "Mô hình Groq chép lời",
            "",
            settings.groq_stt_model)
        groq_chat_entry = field(
            adv_inner, "Mô hình Groq/Cloudflare viết lại",
            "",
            settings.groq_chat_model)
        export_folder_entry = field(
            adv_inner, "Thư mục tự xuất Word",
            "Để trống = Documents/BienBanHop.", settings.export_folder,
            "Để trống dùng Documents/BienBanHop")
        ctk.CTkLabel(
            adv_inner, text="Từ điển thuật ngữ",
            font=_font(12, bold=True), text_color=TEXT).pack(
                anchor="w", pady=(8, 2))
        glossary_box = ctk.CTkTextbox(
            adv_inner, wrap="word", font=_font(12), height=90,
            fg_color=CARD_ALT, text_color=TEXT, border_width=1,
            border_color=BORDER)
        glossary_box.pack(fill="x")
        glossary_box.insert("1.0", settings.glossary)
        ctk.CTkLabel(
            adv_inner,
            text="Tên riêng, viết tắt hay gặp (cách nhau dấu phẩy).",
            font=_font(11), text_color=MUTED, wraplength=580,
            justify="left").pack(anchor="w", pady=(2, 0))
        ctk.CTkLabel(
            adv_inner,
            text=f"{APP_NAME}\n{COPYRIGHT_LINE}\n{AUTHOR_LINE}",
            font=_font(11), text_color=MUTED, justify="left").pack(
                anchor="w", pady=(14, 0))

        def save() -> None:
            old_source = settings.online_source
            old_gemini_key = settings.gemini_api_key
            settings.online_enabled = bool(online_var.get())
            settings.online_source = source_var.get()
            if settings.online_source != old_source:
                # Tự đổi tab nguồn = chọn nguồn đó dùng trước ngay;
                # không đổi thì giữ tự động Gemini->Groq->Cloudflare.
                settings.online_preferred_source = \
                    settings.online_source
            settings.use_personal_api = (
                settings.online_source == "groq")
            settings.groq_api_key = groq_key_entry.get().strip()
            settings.proxy_url = proxy_url_entry.get().strip()
            settings.proxy_token = proxy_token_entry.get().strip()
            settings.gemini_api_key = gemini_key_entry.get().strip()
            if settings.gemini_api_key:
                settings.gemini_prompt_dismissed = True
            settings.ai_enabled = bool(online_ai.gemini_mode(settings))
            settings.gemini_model = (
                "auto" if chosen(model_mode_labels, model_mode_var,
                                 "auto") == "auto"
                else model_entry.get().strip() or "auto")
            settings.stt_mode = chosen(stt_labels, stt_var, "auto")
            settings.model = chosen(
                model_labels, model_var, settings.model)
            settings.quality = chosen(
                QUALITY_LABELS, quality_var, settings.quality)
            settings.auto_final_transcribe = bool(final_var.get())
            settings.auto_diarization = bool(diar_var.get())
            settings.auto_rewrite_minutes = bool(auto_rewrite_var.get())
            settings.auto_export_word = bool(auto_export_var.get())
            settings.template = chosen(
                template_labels, template_var, settings.template)
            settings.organization = normalize_vietnamese_text(
                org_entry.get())
            settings.place = (normalize_vietnamese_text(place_entry.get())
                              or "TP. Hồ Chí Minh")
            settings.default_chair = normalize_vietnamese_text(
                chair_entry.get())
            settings.default_secretary = normalize_vietnamese_text(
                secretary_entry.get())
            mic = chosen(mic_labels, mic_var, "Micro mặc định")
            settings.microphone = "" if mic == "Micro mặc định" else mic
            settings.theme = chosen(theme_labels, theme_var, "light")
            settings.ui_scale = clamp_user_ui_scale(
                chosen(ui_scale_labels, ui_scale_var, "1.0"))
            settings.auto_check_update = bool(update_var.get())
            settings.send_error_logs = bool(error_log_var.get())
            settings.ai_provider = chosen(
                provider_labels, provider_var, "auto")
            settings.device = chosen(DEVICE_LABELS, device_var, "cpu")
            settings.groq_stt_model = (
                groq_stt_entry.get().strip() or settings.groq_stt_model)
            settings.groq_chat_model = (
                groq_chat_entry.get().strip() or settings.groq_chat_model)
            settings.export_folder = export_folder_entry.get().strip()
            settings.glossary = normalize_vietnamese_text(
                glossary_box.get("1.0", "end"))
            save_settings(settings)
            dialog.destroy()
            # Áp dụng ngay từ câu kế tiếp, không cần khởi động lại
            # hay kiểm tra lại làm đơ giao diện; câu đang chép xong
            # bằng nguồn cũ, hàng đợi giữ nguyên.
            self._source_router.set_sources(
                [item["source"] for item in
                 online_ai.priority_chain(settings)])
            if settings.online_preferred_source:
                self._source_router.manual_select(
                    settings.online_preferred_source)
            if settings.gemini_api_key != old_gemini_key:
                self._source_router.clear_down("gemini_live")
                self._gemini_fallback = False
            self.transcriber.update_online_config(self._online_config())
            self._sync_gemini_streamer()
            self.auto_minutes_var.set(settings.auto_rewrite_minutes)
            ctk.set_appearance_mode(settings.theme)
            self.theme_button.configure(
                text="☀ Sáng" if settings.theme == "dark" else "🌙 Tối")
            self.model_menu.set(settings.model)
            self.device_menu.set(DEVICE_LABELS[settings.device])
            self.quality_menu.set(QUALITY_LABELS[settings.quality])
            if settings.microphone in mic_names:
                self.mic_menu.set(settings.microphone)
            self._apply_user_ui_scale(settings.ui_scale)
            self.refresh_minutes_panels(force=True)
            self._apply_online_source(
                self._source_router.sticky
                or online_ai.first_priority_source(settings),
                "", force=True)
            self._refresh_mode_badge()
            self.set_status(
                "Đã lưu cài đặt, áp dụng ngay từ câu kế tiếp. "
                + (self._router_status_text()
                   or "Thứ tự ưu tiên API: "
                      "Gemini -> Groq -> Cloudflare."))

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(
            buttons, text="Lưu cài đặt", font=_font(13, bold=True),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="white",
            command=save).pack(side="right")
        ctk.CTkButton(
            buttons, text="Hủy", fg_color=BTN_SOFT,
            hover_color=BTN_HOVER, text_color=TEXT,
            command=dialog.destroy).pack(side="right", padx=(0, 8))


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
        _poll_started = time.perf_counter()
        for level, peak in self.level_meter.drain():
            self.current_level = level
            self.current_peak = peak
        if self.recorder.recording and not self.recorder.paused:
            self.levels.append((self.current_level, self._wave_color))
            # _set_label bỏ qua chữ trùng: timer chỉ vẽ lại khi đổi
            # giây, cảnh báo âm lượng chỉ khi đổi trạng thái.
            self._set_label(
                self.timer_label, format_clock(self.recorder.elapsed))
            # Cảnh báo có trễ + vùng chết: micro quanh ngưỡng không
            # còn làm dòng cảnh báo chớp tắt/bật theo từng vòng poll.
            _warn = self._level_warning_state.update(
                self.current_level, self.current_peak,
                time.monotonic())
            self._set_label(
                self.level_warning,
                "⚠ Âm quá lớn, dễ rè - đưa micro ra xa hơn"
                if _warn == "loud" else
                "⚠ Âm rất nhỏ - kiểm tra micro / nói gần hơn"
                if _warn == "quiet" else "")
            pending = self.transcriber.pending
            if pending and self.settings.online_enabled and \
                    getattr(self, "_online_light", "") != "sending":
                self._set_online_light("sending")
            elif not pending and \
                    getattr(self, "_online_light", "") == "sending":
                self._set_online_light("ok")
            # Dòng trạng thái trực tiếp (bộ đếm Gemini đổi mỗi vòng
            # poll) chỉ hiện tối đa 1 lần/giây và khi chữ đổi.
            if not self._first_text_seen and self._record_started_at:
                waited = time.monotonic() - self._record_started_at
                live_text = (
                    f"Đang ghi + đệm âm thanh · đang kết nối nguồn "
                    f"chép lời ({waited:.0f} giây) — chữ hiện ngay "
                    "khi kết nối xong, không mất tiếng đầu buổi...")
            elif self._gemini_banner:
                live_text = self._gemini_banner
            elif self._gemini_streamer is not None \
                    and not self._gemini_fallback:
                live_text = self._gemini_streamer.status_text()
            elif pending:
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
                live_text = (
                    f"Đang chuyển {pending} câu{wait_text}{hint}...")
            else:
                live_text = "Đang nghe - chữ và biên bản hiện trực tiếp"
            shown = self._live_status_gate.offer(
                live_text, time.monotonic())
            if shown is not None:
                self._set_label(self.live_status, shown)
        # Không ghi âm thì sóng âm đứng yên: trước đây vẫn đẩy cột
        # 0 vào mỗi vòng poll nên sóng chạy qua chạy lại cả lúc nghỉ.
        self._draw_waveform()
        self._flush_status_gates()

        # Gộp mọi sự kiện vào MỘT nhịp 250ms: câu mới chỉ thêm hàng,
        # biên bản/trạng thái làm mới một lần cuối nhịp; sự kiện
        # người nói dồn dập chỉ giữ bản mới nhất (nhãn nhảy qua lại
        # giữa hai người làm thẻ màu chớp liên tục).
        _events = list(self._pending_events)
        self._pending_events = []
        while True:
            try:
                _events.append(self.events.get_nowait())
            except queue.Empty:
                break
        _last_speaker = None
        for _kind, _payload in _events:
            if _kind == "speaker_detected":
                _last_speaker = _payload
        _segments_added = 0
        self._batching_events = True
        try:
            for _index, (_kind, _payload) in enumerate(_events):
                # Ngân sách khung hình: xử lý sự kiện tối đa ~12ms
                # mỗi nhịp, phần còn lại để nhịp sau — một loạt câu
                # về cùng lúc không còn đóng băng giao diện.
                if (_index and (time.perf_counter() - _poll_started)
                        > 0.012):
                    self._pending_events = _events[_index:]
                    break
                if _kind == "speaker_detected" \
                        and _payload is not _last_speaker:
                    continue
                if _kind in ("segment", "gemini_final"):
                    _segments_added += 1
                self._handle_event(_kind, _payload)
        finally:
            self._batching_events = False
        if _segments_added:
            self.refresh_minutes_panels()
            self.set_status(
                f"Đã tự lưu lúc {datetime.now().strftime('%H:%M:%S')}"
                f" · {len(self.meeting.speech_segments)} câu · "
                f"{self._word_count_cached} từ")
        # Nhật ký chẩn đoán giật: mỗi phút một dòng đếm cập nhật
        # bố cục theo loại, để lần sau nhìn số biết phần nào còn dày.
        _summary = self._layout_counter.maybe_summary(
            time.monotonic())
        if _summary:
            _summary += " | " + self._frame_tracker.summary_and_reset()
            try:
                os.makedirs(APP_HOME, exist_ok=True)
                with open(os.path.join(APP_HOME,
                                       "ui-jitter-debug.log"),
                          "a", encoding="utf-8") as _fh:
                    _fh.write(
                        f"{datetime.now().isoformat(timespec='seconds')}"
                        f" {_summary}\n")
            except Exception:
                pass
        if not self.recorder.recording:
            # Xả bề ngang xuống dòng đã đóng băng lúc ghi âm.
            for _flush in list(self._wraplength_flushers):
                try:
                    _flush()
                except Exception:
                    pass
        self._maybe_finalize()
        if self._minutes_refresh_pending:
            self.refresh_minutes_panels()
        self._maybe_auto_rewrite()
        self._frame_tracker.record(
            (time.perf_counter() - _poll_started) * 1000.0)
        self.root.after(250, self._poll)

    def _handle_event(self, kind: str, payload) -> None:
        if kind == "speaker_detected":
            changed = payload.label != self.current_speaker
            self.current_speaker = payload.label
            self._wave_color = payload.color
            if changed:
                self._rebuild_speaker_chips()
            if self.recorder.recording and not self.recorder.paused:
                self._set_label(
                    self.record_status,
                    f"Đang ghi âm · {payload.label}",
                    text_color=payload.color)
        elif kind == "minutes_rendered":
            meeting_id, content = payload
            self._minutes_render_running = False
            if (meeting_id == self.meeting.id and content.strip()
                    and not self._auto_ai.manual_lock
                    and not self._minutes_user_edited()
                    and not (self._auto_ai_text
                             and self._auto_ai_meeting_id
                             == self.meeting.id)):
                if content.strip() != \
                        self._last_minutes_rendered.strip():
                    self._set_minutes_text(content)
            if len(self.meeting.segments) != \
                    self._minutes_render_count:
                self._minutes_refresh_pending = True
        elif kind == "microphones":
            self.microphones = list(payload or [])
            names = ["Micro mặc định"] + [
                d["name"] for d in self.microphones]
            try:
                self.mic_menu.configure(values=names)
                if self.settings.microphone in names:
                    self.mic_menu.set(self.settings.microphone)
            except Exception:
                pass
        elif kind == "gemini_prewarmed":
            if not self.recorder.recording:
                self.set_status(
                    f"Gemini Live sẵn sàng ({payload}); bấm ghi âm "
                    "là chép lời ngay.")
        elif kind == "online_source":
            source, reason = payload
            self._apply_online_source(source, reason)
        elif kind == "segment":
            self._first_text_seen = True
            self._insert_segment(payload)
        elif kind == "gemini_partial":
            self._first_text_seen = True
            text, _start = payload
            self._set_partial_text(text)
            self._set_online_light("sending")
        elif kind == "gemini_final":
            self._first_text_seen = True
            text, start, end = payload
            self._source_router.record_success("gemini_live")
            self._gemini_utterance_buffer.clear()
            self._set_partial_text("")
            self._insert_segment(Segment(
                start=start, end=max(end, start),
                speaker=self.current_speaker, text=text))
        elif kind == "gemini_status":
            self.set_status(payload)
        elif kind == "gemini_fallback_audio":
            self._gemini_sliced_fallback = list(payload or [])
        elif kind == "gemini_fallback":
            # Streaming chết hẳn: câu nói từ giờ đi đường dự phòng
            # từng câu; phần đã stream vẫn còn trong WAV cho lượt
            # chép lại chính xác cuối buổi.
            self._gemini_fallback = True
            self._gemini_streamer = None
            self._gemini_streamer_key = ""
            self._set_partial_text("")
            kind_err = online_ai.error_kind(str(payload))
            reason = ("Gemini "
                      + online_ai.classify_online_error(str(payload)))
            # Ghi vào bộ điều phối: Gemini nghỉ đủ lâu mới xét quay
            # lại bằng kiểm tra nhẹ, không nhảy qua lại.
            self._source_router.record_failure(
                "gemini_live", kind_err, reason,
                online_ai.cooldown_for_kind(kind_err),
                force_demote=True)
            _next = self._source_router.sticky or next(
                (item["source"] for item in
                 online_ai.priority_chain(self.settings)
                 if item["source"] != "gemini_live"), "")
            self._apply_online_source(_next, reason, force=True)
            self._set_online_light("error")
            buffered = list(self._gemini_utterance_buffer)
            self._gemini_utterance_buffer.clear()
            if not buffered and self._gemini_sliced_fallback:
                # VAD không cắt được câu nào (micro rất nhỏ): dùng
                # câu cắt theo năng lượng từ đệm streaming.
                buffered = [
                    Utterance(start=start, end=end, audio=audio,
                              speaker=self.current_speaker)
                    for audio, start, end
                    in self._gemini_sliced_fallback]
            self._gemini_sliced_fallback = []
            for utterance in buffered:
                self.transcriber.submit(utterance)
            self._gemini_banner = (
                "⚠ Gemini Live không trả chữ — đã chuyển dự phòng, "
                f"phát lại {len(buffered)} câu đã nói. Nhật ký "
                f"chẩn đoán: {gemini_live.debug_log_path()}")
            self.live_status.configure(text=self._gemini_banner)
            self.set_status(
                f"⚠ {payload} Đã phát lại {len(buffered)} câu đã nói "
                "qua đường dự phòng, chữ sẽ hiện ngay.")
        elif kind == "gemini_recovered":
            if self.recorder.recording and self._gemini_fallback:
                self._gemini_fallback = False
                self._sync_gemini_streamer()
                self.set_status(
                    "🌐 Gemini Live đã dùng lại được, app quay về "
                    "streaming từ câu kế tiếp.")
        elif kind == "finalize_progress":
            step, text = payload
            self.record_status.configure(text=text, text_color=AMBER)
            self.set_status(text)
            if self._final_dialog_label is not None:
                self._final_dialog_label.configure(text=text)
            if step >= 3 and self._finalize_cancel_button is not None:
                self._finalize_cancel_button.configure(
                    state="disabled", text="Đang xuất Word...")
        elif kind == "final_export_done":
            meeting_id, result, override, start_override = payload
            self.busy_file = False
            self._final_pass_active = False
            self._close_final_dialog()
            if result.path:
                self._auto_exported_path = result.path
            if meeting_id == self.meeting.id:
                if result.new_segments:
                    kept = [seg for seg in self.meeting.segments
                            if seg.kind != "speech"]
                    self.meeting.segments = sorted(
                        kept + result.new_segments,
                        key=lambda seg: (seg.start, seg.created_at))
                    self.store.replace_segments(self.meeting)
                    self._rebuild_transcript()
                if override.strip() and \
                        self.meeting.summary_override == start_override:
                    self.meeting.summary_override = override
                    self._auto_ai_text = override
                    self._auto_ai_meeting_id = meeting_id
                self.meeting.status = "done"
                self.store.save_meeting(self.meeting)
                self.refresh_minutes_panels(force=True)
                self.refresh_library()
            self.record_status.configure(
                text="Đã hoàn tất cuộc họp", text_color=GREEN)
            self.live_status.configure(text="")
            if result.path:
                self.set_status(
                    f"✅ Đã hoàn chỉnh nội dung và xuất biên bản "
                    f"Word: {result.path}"
                    + (f" {result.note}" if result.note else ""))
                if messagebox.askyesno(
                        "Đã xuất biên bản Word",
                        f"Đã hoàn chỉnh toàn bộ nội dung và xuất "
                        f"biên bản Word:\n{result.path}\n"
                        + (f"\n{result.note}\n" if result.note else "")
                        + "\nMở thư mục chứa file?"):
                    self._open_folder(os.path.dirname(result.path))
            else:
                self.set_status(
                    "Đã hoàn chỉnh nội dung cuộc họp; tự xuất Word "
                    "đang tắt nên chưa xuất file."
                    + (f" {result.note}" if result.note else ""))
        elif kind == "final_export_error":
            self.busy_file = False
            self._final_pass_active = False
            self._close_final_dialog()
            self.meeting.status = "done"
            self.store.save_meeting(self.meeting)
            self.record_status.configure(
                text="Đã hoàn tất cuộc họp", text_color=GREEN)
            self.set_status(
                f"Chưa tự xuất được Word ({payload}); nội dung vẫn "
                "đầy đủ, bấm Xuất Word để xuất thủ công.")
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
            self.tabs.set("Biên bản")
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
                    self._queue_save_meeting()
                    self._set_minutes_text(text)
                    model_note = (
                        f" ({self.settings.gemini_model_resolved})"
                        if self._actual_online_source == "gemini_live"
                        and self.settings.gemini_model_resolved else "")
                    if self._actual_online_source:
                        model_note += (
                            " · nguồn: " + online_ai.ONLINE_SOURCE_LABELS.get(
                                self._actual_online_source,
                                self._actual_online_source))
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
            online_ai.log_online_error(str(payload))
            reason = online_ai.classify_online_error(str(payload))
            self._set_auto_ai_status(
                f"AI online chưa viết lại được ({reason}): giữ biên "
                f"bản hiện tại, tự thử lại sau khoảng {int(wait)} giây.")
        elif kind == "ai_cancelled":
            self._close_ai_progress()
            self.set_status("Đã hủy viết lại biên bản bằng AI.")
        elif kind == "ai_error":
            self._close_ai_progress()
            reason = online_ai.classify_online_error(str(payload))
            clean = (f"AI online chưa viết lại được ({reason}). "
                     "Biên bản hiện tại vẫn giữ nguyên; thử lại sau "
                     "ít phút hoặc kiểm tra khóa trong Cài đặt.")
            self.set_status(clean)
            messagebox.showerror("Không viết lại được biên bản", clean)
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

    def _draw_waveform(self, force: bool = False) -> None:
        """Vẽ sóng âm bằng cột tái sử dụng, chỉ cột đổi mới cập nhật.

        Trước đây mỗi vòng poll xóa sạch canvas và tạo lại 73 đường
        — nhấp nháy rõ và tốn CPU máy yếu. Nay cột được tạo một lần,
        khung hình sau chỉ coords/itemconfigure cột thật sự thay
        đổi, nhịp vẽ tối đa ~12 khung/giây, lúc nghỉ đứng yên.
        Cùng một người phát biểu = cùng một màu sóng; khoảng lặng
        màu nhạt, âm quá lớn báo đỏ để tránh rè.
        """
        canvas = self.waveform
        width = max(canvas.winfo_width(), 2)
        height = max(canvas.winfo_height(), 2)
        resized = (width, height) != self._wave_size
        if not resized and not self.recorder.recording and not force:
            return
        if not self._wave_limiter.allow(time.monotonic(),
                                        force=force or resized):
            return
        bars = waveform_bars(list(self.levels), width, height,
                             loud_color=RECORD_RED)
        center = height / 2
        center_color = ("#3A4470" if ctk.get_appearance_mode() == "Dark"
                        else "#C9BFF5")
        if resized or len(self._wave_items) != len(bars):
            canvas.delete("all")
            self._wave_center_item = canvas.create_line(
                10, center, width - 10, center, fill=center_color)
            self._wave_items = [
                canvas.create_line(
                    x, y1, x, y2, fill=color, width=bar_width,
                    capstyle=tk.ROUND)
                for x, y1, y2, bar_width, color in bars]
            self._wave_size = (width, height)
            self._wave_bars_drawn = bars
            return
        _changed = changed_bar_indexes(self._wave_bars_drawn, bars)
        if _changed:
            self._layout_counter.record("waveform", time.monotonic())
        for index in _changed:
            x, y1, y2, bar_width, color = bars[index]
            item = self._wave_items[index]
            canvas.coords(item, x, y1, x, y2)
            canvas.itemconfigure(item, fill=color, width=bar_width)
        self._wave_bars_drawn = bars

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
        # Đang gõ trong ô nhập thì nhường trọn phím cho bộ gõ tiếng
        # Việt: VNI bỏ dấu bằng chính phím số 1-9 (a1 -> á), phím
        # tắt chọn người nói không được nuốt/chèn vào giữa chữ.
        focus = self.root.focus_get()
        if focus is not None and is_text_input_class(
                focus.winfo_class()):
            return
        # Chỉ phím số trơn mới là phím tắt; Ctrl/Alt+số để hệ điều
        # hành/bộ gõ xử lý.
        if int(getattr(event, "state", 0) or 0) & 0x000C:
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
        self._flush_saves()
        self.player.stop()
        self.root.destroy()


def main() -> None:
    root = ctk.CTk()
    MeetingApp(root)
    root.mainloop()
