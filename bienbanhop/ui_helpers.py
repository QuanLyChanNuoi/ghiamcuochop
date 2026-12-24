"""Helper thuần cho giao diện: accordion Cài đặt + nhập tiếng Việt.

Tách khỏi ui.py để kiểm thử không cần mở cửa sổ Tk. Hai việc chính:

- ``AccordionState``: Cài đặt chỉ mở đúng một mục tại một thời điểm,
  bấm mục khác thì mục đang mở tự gập lại (menu gọn, thao tác mới
  bung ra). Bấm lại mục đang mở thì gập hết.
- Chuẩn hóa chữ tiếng Việt về dạng dựng sẵn (NFC): bộ gõ
  Unikey/EVKey (Telex/VNI) và dán từ Word/Zalo có thể cho chữ ở
  dạng tổ hợp (NFD, dấu rời); lưu nguyên dạng đó khiến tìm kiếm,
  so khớp tên và xuất Word lệch nhau dù nhìn giống hệt. Chuẩn hóa
  khi đọc từ ô nhập, không chặn phím nào trong lúc gõ.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

# Font giao diện: Segoe UI có sẵn trên Windows, đủ dấu tiếng Việt
# dựng sẵn + tổ hợp; đặt tường minh cho mọi ô nhập để không rơi về
# font mặc định thiếu glyph làm dấu hiển thị sai/mất.
VIETNAMESE_FONT_FAMILY = "Segoe UI"

# Lớp widget Tk được coi là ô nhập chữ: phím tắt số chọn người nói
# (1-9) phải nhường hoàn toàn cho các ô này, vì bộ gõ VNI dùng
# chính các phím số để bỏ dấu (a1 -> á, o6 -> ô...).
TEXT_INPUT_CLASSES = frozenset({
    "Entry", "Text", "TEntry", "TCombobox", "Spinbox", "TSpinbox",
})


def normalize_vietnamese_text(value) -> str:
    """Chuẩn hóa chữ về NFC và cắt khoảng trắng hai đầu.

    Không bỏ dấu, không lọc ký tự: mọi chữ tiếng Việt người dùng
    gõ/dán đều giữ nguyên, chỉ gom dấu tổ hợp thành chữ dựng sẵn.
    """
    if value is None:
        return ""
    return unicodedata.normalize("NFC", str(value)).strip()


def is_text_input_class(widget_class) -> bool:
    """Widget đang focus có phải ô nhập chữ hay không."""
    return str(widget_class or "") in TEXT_INPUT_CLASSES


# ------------------------------------------------------------------
# Chuyển VNI/Telex dự phòng ngay trong app
#
# Ảnh chụp của Nguyễn: gõ "Phong2 hop5 chi cuc5" trong ô thông tin
# biên bản mà chữ số vẫn nguyên — bộ gõ Unikey/EVKey không ghép được
# dấu trong CustomTkinter Entry trên máy của anh. Ngoài việc đổi ô
# nhập sang Tk Entry gốc (IME nhận trọn phím), app tự chuyển chuỗi
# VNI thành tiếng Việt ngay khi gõ, nên bộ gõ tắt/lỗi vẫn ra dấu:
# Phong2 -> Phòng, hop5 -> họp, cuc5 -> cục, Nguye64n -> Nguyễn,
# D9i5nh -> Định, Lua65t -> Luật.
#
# Chỉ chuyển từ (token) ngay trước con trỏ và chỉ khi phím vừa gõ là
# phím dấu, nên số liệu bình thường không bị đụng: "2026", "tháng12",
# "KV2", "CS1", email "a.b1@..." đều giữ nguyên. Nếu bộ gõ đã ghép
# dấu sẵn (text đã là "Phòng") thì không còn phím số trong từ nên
# hàm không làm gì — không chuyển hai lần.
# ------------------------------------------------------------------

_TONE_MARKS = {
    "1": "́",  # sắc
    "2": "̀",  # huyền
    "3": "̉",  # hỏi
    "4": "̃",  # ngã
    "5": "̣",  # nặng
}
_TELEX_TONES = {
    "s": "́", "f": "̀", "r": "̉",
    "x": "̃", "j": "̣",
}
_CIRCUMFLEX = "̂"
_BREVE = "̆"
_HORN = "̛"
_SHAPE_MARKS = {_CIRCUMFLEX, _BREVE, _HORN}
_TONE_MARK_SET = frozenset(_TONE_MARKS.values())
_VOWEL_BASES = frozenset("aeiouy")


def _split_char(char: str):
    """Tách một chữ thành (chữ gốc, dấu mũ/móc/trăng, dấu thanh)."""
    decomposed = unicodedata.normalize("NFD", char)
    base = decomposed[:1]
    shape = ""
    tone = ""
    for mark in decomposed[1:]:
        if mark in _SHAPE_MARKS:
            shape = mark
        elif mark in _TONE_MARK_SET:
            tone = mark
    return base, shape, tone


def _join_char(base: str, shape: str = "", tone: str = "") -> str:
    return unicodedata.normalize("NFC", base + shape + tone)


def _is_vowel(char: str) -> bool:
    return _split_char(char)[0].lower() in _VOWEL_BASES


def _has_diacritic(word: str) -> bool:
    return any(
        _split_char(char)[1] or _split_char(char)[2]
        or char in "đĐ"
        for char in word)


def _tone_vowel_index(word: str) -> int:
    """Vị trí nguyên âm nhận dấu thanh trong một âm tiết."""
    vowels = [i for i, char in enumerate(word) if _is_vowel(char)]
    if not vowels:
        return -1
    # Nguyên âm đã có mũ/móc/trăng nhận thanh; cụm ươ/iê/uô lấy
    # nguyên âm có dấu cuối cùng (tươi, điều, muốn).
    shaped = [i for i in vowels if _split_char(word[i])[1]]
    if shaped:
        return shaped[-1]
    # Cụm nguyên âm liên tiếp chứa nguyên âm chính.
    clusters = []
    start = vowels[0]
    previous = vowels[0]
    for index in vowels[1:]:
        if index == previous + 1:
            previous = index
        else:
            clusters.append((start, previous))
            start = previous = index
    clusters.append((start, previous))
    # Âm tiết tiếng Việt có một cụm nguyên âm chính; lấy cụm dài
    # nhất (phòng phụ âm đầu/cuối không chứa nguyên âm).
    first, last = max(clusters, key=lambda span: span[1] - span[0])
    cluster = word[first:last + 1].lower()
    if len(cluster) == 1:
        return first
    if len(cluster) >= 3:
        return first + 1  # ngoài, khuấy (â đã bắt ở nhánh shaped)
    # Hai nguyên âm, bỏ dấu kiểu mới: oa/oe/uy thanh ở nguyên âm
    # đầu (hòa, khỏe, thủy); ia/ua sau gi/qu thanh ở a (giá, quà),
    # uy sau qu thanh ở y (quý), còn lại ở nguyên âm đầu (mía,
    # mùa, bài, báo, sáu, nói, túi, mèo).
    onset = word[:first].lower()
    if cluster == "uy" and onset in ("q", "qu"):
        return last
    if cluster in ("ia", "ua") and onset in ("gi", "qu", "g", "q"):
        return last
    return first


def _apply_tone(word: str, tone: str) -> str:
    """Đặt (hoặc bỏ, tone='') dấu thanh lên nguyên âm chính."""
    index = _tone_vowel_index(word)
    if index < 0:
        return word
    chars = list(word)
    # Bỏ thanh cũ ở mọi nguyên âm trước khi đặt thanh mới.
    for i, char in enumerate(chars):
        if _is_vowel(char):
            base, shape, _old = _split_char(char)
            chars[i] = _join_char(base, shape)
    base, shape, _old = _split_char(chars[index])
    chars[index] = _join_char(base, shape, tone)
    return "".join(chars)


def _apply_shape(word: str, digit: str) -> str | None:
    """VNI 6/7/8: mũ (â ê ô), móc (ơ ư), trăng (ă)."""
    if digit == "6":
        eligible, shape = "aeo", _CIRCUMFLEX
    elif digit == "7":
        eligible, shape = "ou", _HORN
    elif digit == "8":
        eligible, shape = "a", _BREVE
    else:
        return None
    chars = list(word)
    # uo7 -> ươ: móc cả hai nguyên âm như Unikey VNI.
    if digit == "7" and len(chars) >= 2:
        pair = "".join(
            _split_char(char)[0].lower() for char in chars[-2:])
        if pair == "uo":
            for i in (len(chars) - 2, len(chars) - 1):
                base, _shape, tone = _split_char(chars[i])
                chars[i] = _join_char(base, _HORN, tone)
            return "".join(chars)
    for i in range(len(chars) - 1, -1, -1):
        base, _shape, tone = _split_char(chars[i])
        if base.lower() in eligible:
            chars[i] = _join_char(base, shape, tone)
            return "".join(chars)
    return None


def _strip_diacritics(word: str) -> str:
    """VNI 0 / Telex z: bỏ mọi dấu của từ."""
    result = []
    for char in word:
        if char == "đ":
            result.append("d")
        elif char == "Đ":
            result.append("D")
        else:
            result.append(_split_char(char)[0])
    return "".join(result)


def convert_vni_word(word: str, digit: str) -> str | None:
    """Chuyển một từ vừa gõ thêm phím số VNI; None nếu không đổi."""
    if not word or not word.isalpha():
        return None
    lower = word.lower()
    if digit == "9":
        if lower.endswith("d"):
            return word[:-1] + ("Đ" if word[-1].isupper() else "đ")
        return None
    if digit == "0":
        return _strip_diacritics(word) if _has_diacritic(word) else None
    if digit in _TONE_MARKS:
        # Từ một chữ cái + số thường là mã/phòng (A4, B2...), không
        # phải bỏ dấu; trừ nguyên âm đã có mũ/móc/trăng (a61 -> ấ).
        if not any(_is_vowel(c) for c in word):
            return None
        if len(word) < 2 and not _has_diacritic(word):
            return None
        return _apply_tone(word, _TONE_MARKS[digit])
    if digit in ("6", "7", "8"):
        return _apply_shape(word, digit)
    return None


_TELEX_SHAPES = {
    "aa": ("a", _CIRCUMFLEX), "ee": ("e", _CIRCUMFLEX),
    "oo": ("o", _CIRCUMFLEX), "aw": ("a", _BREVE),
    "ow": ("o", _HORN), "uw": ("u", _HORN),
}


def convert_telex_word(word: str, key: str) -> str | None:
    """Chuyển Telex thận trọng; None nếu không chắc là Telex.

    Chỉ chuyển khi gần như chắc chắn người dùng đang gõ Telex:
    từ đã có dấu tiếng Việt, hoặc thanh nặng j sau c/p/t
    (hojp -> họp, cujc -> cục), hoặc thanh trước ng/nh/ch
    (phofng -> Phòng), hoặc dd/aa/ee/oo/aw/ow/uw trong từ ngắn
    kiểu âm tiết Việt. Từ tiếng Anh như "meeting"/"flash" không
    bị đụng vì người dùng chính của app gõ VNI.
    """
    if not word or not word.isalpha() or len(key) != 1:
        return None
    lower = word.lower()
    key = key.lower()
    if key == "z":
        return _strip_diacritics(word) if _has_diacritic(word) else None
    # Thanh Telex nằm giữa từ khi phụ âm cuối gõ sau phím thanh:
    # hoj+p -> họp, cuj+c -> cục, phof+ng -> Phòng. Mẫu nguyên âm
    # + j + c/p/t và nguyên âm + s/f/r/x + ng/nh/ch gần như không
    # xuất hiện trong tiếng Anh nên chuyển an toàn.
    for final in ("ng", "nh", "ch", "c", "p", "t"):
        if not lower.endswith(final) or len(word) <= len(final) + 1:
            continue
        tone_key = lower[-len(final) - 1]
        if tone_key not in _TELEX_TONES:
            continue
        if final in ("c", "p", "t") and tone_key != "j":
            continue
        if final in ("ng", "nh", "ch") and tone_key == "j":
            continue
        stem = word[:-len(final) - 1]
        if stem and any(_is_vowel(c) for c in stem):
            return (_apply_tone(stem, _TELEX_TONES[tone_key])
                    + word[-len(final):])
    if key in _TELEX_TONES:
        stem = word[:-1]
        if not stem or not any(_is_vowel(c) for c in stem):
            return None
        if not _has_diacritic(stem):
            return None
        return _apply_tone(stem, _TELEX_TONES[key])
    pair = lower[-2:] if len(word) >= 2 else ""
    if pair == "dd":
        stem = word[:-2]
        # "add" tiếng Anh giữ nguyên: dd chỉ chuyển khi đứng đầu
        # âm tiết (ddi -> đi, Ddinhj -> Định).
        if stem:
            return None
        return "Đ" if word[0].isupper() else "đ"
    if pair in _TELEX_SHAPES and key == pair[1]:
        base, shape = _TELEX_SHAPES[pair]
        stem = word[:-2]
        # Chỉ khi phần trước là phụ âm đầu kiểu Việt và chưa có
        # nguyên âm khác: Nguye+e -> Nguyê, nhưng mee trong
        # "meeting" cũng khớp... nên đòi thêm: từ hiện tại tối đa
        # 6 chữ và không kết thúc bằng cụm phụ âm lạ. Người gõ
        # VNI gõ "meeting" vẫn bị đổi thành "mêting" nếu bật
        # Telex đầy đủ — vì vậy chỉ chuyển khi từ đã chứa đ/dấu
        # hoặc bắt đầu bằng phụ âm ghép Việt (ng, ngh, nh, ch,
        # tr, gi, qu, kh, ph, th, gh).
        onset = stem.lower()
        viet_onset = onset.startswith(
            ("ng", "nh", "ch", "tr", "gi", "qu", "kh", "ph",
             "th", "gh"))
        if not (_has_diacritic(word) or viet_onset):
            return None
        vowel = _join_char(
            base.upper() if word[-2].isupper() else base, shape)
        return stem + vowel
    return None


def convert_vietnamese_typing(text: str, cursor: int | None = None):
    """Chuyển phím dấu vừa gõ ngay trước con trỏ, giữ nguyên còn lại.

    Trả (text_mới, cursor_mới). Không đổi gì thì trả nguyên trạng.
    Chỉ xét từ liền trước con trỏ: email (có @/. trước từ), số liệu
    (từ chứa chữ số khác) và mã không nguyên âm (KV2) không bị đụng.
    """
    if cursor is None:
        cursor = len(text)
    cursor = max(0, min(cursor, len(text)))
    if cursor == 0:
        return text, cursor
    key = text[cursor - 1]
    start = cursor - 1
    while start > 0 and text[start - 1].isalnum():
        start -= 1
    token = text[start:cursor]
    if not token:
        return text, cursor
    # Email/tên file/mã có dấu chấm/gạch nối ngay trước từ: bỏ qua.
    if start > 0 and text[start - 1] in "@._-/\\":
        return text, cursor
    converted = None
    if key.isdigit():
        word = token[:-1]
        # Từ chứa chữ số khác (tháng12, 2026) là số liệu, không dấu.
        if word and word.isalpha():
            converted = convert_vni_word(word, key)
    elif key.isalpha():
        converted = convert_telex_word(token, key)
    if not converted or converted == token:
        return text, cursor
    new_text = text[:start] + converted + text[cursor:]
    return new_text, start + len(converted)


@dataclass
class AccordionState:
    """Trạng thái accordion: tối đa một mục đang mở."""

    keys: tuple = ()
    open_key: str | None = None
    _known: set = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        self.keys = tuple(self.keys)
        self._known = set(self.keys)
        if self.open_key not in self._known:
            self.open_key = None

    def is_open(self, key: str) -> bool:
        return self.open_key == key

    def open(self, key: str) -> str | None:
        """Mở đúng một mục, các mục khác tự gập. Trả mục đang mở."""
        if key in self._known:
            self.open_key = key
        return self.open_key

    def close(self) -> None:
        self.open_key = None

    def toggle(self, key: str) -> str | None:
        """Bấm tiêu đề mục: đang mở thì gập, đang gập thì mở riêng nó."""
        if key not in self._known:
            return self.open_key
        self.open_key = None if self.open_key == key else key
        return self.open_key
