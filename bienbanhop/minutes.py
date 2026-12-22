"""Máy biên bản trực tiếp.

Trong lúc ghi âm, mỗi câu vừa chuyển xong được phân loại ngay thành
quyết định / việc cần làm / vấn đề tồn tại / câu hỏi, đồng thời bóc tách
người phụ trách và thời hạn. Toàn bộ xử lý chạy cục bộ bằng luật tiếng Việt,
không cần mạng. Người dùng vẫn sửa được mọi nội dung trước khi xuất bản.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from .models import ActionItem, Decision, Meeting, Segment, format_clock

TEMPLATES: dict[str, dict] = {
    "co_quan_doanh_nghiep": {
        "label": "Biên bản làm việc giữa cơ quan và doanh nghiệp",
        "title": "BIÊN BẢN LÀM VIỆC",
        "subtitle": "Giữa cơ quan và doanh nghiệp",
    },
    "giao_ban": {
        "label": "Biên bản họp giao ban",
        "title": "BIÊN BẢN HỌP GIAO BAN",
        "subtitle": "",
    },
    "chuyen_mon": {
        "label": "Biên bản họp chuyên môn",
        "title": "BIÊN BẢN HỌP CHUYÊN MÔN",
        "subtitle": "",
    },
    "trien_khai": {
        "label": "Biên bản triển khai kế hoạch",
        "title": "BIÊN BẢN TRIỂN KHAI KẾ HOẠCH",
        "subtitle": "",
    },
    "tong_ket": {
        "label": "Biên bản tổng kết / đánh giá",
        "title": "BIÊN BẢN TỔNG KẾT",
        "subtitle": "",
    },
}

_DECISION_RE = re.compile(
    r"(quyết định|thống nhất|kết luận|nhất trí|chốt lại|chốt\b|phê duyệt|"
    r"đồng ý|thông qua|ấn định|chủ trì kết luận|cuộc họp thống nhất)",
    re.IGNORECASE,
)
_ACTION_RE = re.compile(
    r"(giao cho|giao\b|phân công|yêu cầu|đề nghị|chịu trách nhiệm|"
    r"phụ trách|sẽ (thực hiện|báo cáo|hoàn thành|triển khai|gửi|nộp)|"
    r"cần (hoàn thành|thực hiện|báo cáo|triển khai|gửi|nộp|rà soát|kiểm tra)|"
    r"phải (hoàn thành|thực hiện|báo cáo|nộp)|hoàn thành trước|"
    r"báo cáo trước|thực hiện trước|hạn chót|deadline)",
    re.IGNORECASE,
)
_ISSUE_RE = re.compile(
    r"(khó khăn|vướng mắc|tồn tại|bất cập|chưa (hoàn thành|đạt|kịp|xong)|"
    r"thiếu hụt|chậm tiến độ|nguy cơ|rủi ro|phát sinh|chưa thống nhất|"
    r"ý kiến khác|kiến nghị|đề xuất)",
    re.IGNORECASE,
)
_QUESTION_RE = re.compile(
    r"(\?|làm rõ|giải trình|trả lời câu hỏi|thắc mắc)", re.IGNORECASE
)
_DEADLINE_PATTERNS = [
    re.compile(
        r"(trước|hạn(?: chót)?|đến|vào|ngày)\s+"
        r"(\d{1,2}/\d{1,2}(?:/\d{2,4})?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(trước|trong|đến|hạn(?: chót)?)\s+"
        r"(cuối tuần này|cuối tuần|cuối tháng này|cuối tháng|tuần này|"
        r"tháng này|quý này|hôm nay|ngày mai|chiều nay|sáng mai)",
        re.IGNORECASE,
    ),
    re.compile(r"(trong vòng|trong)\s+(\d+\s*(?:ngày|tuần|tháng))", re.IGNORECASE),
    re.compile(
        r"(thứ\s+(?:hai|ba|tư|năm|sáu|bảy)|chủ nhật)\s*(?:tuần này|tuần sau)?",
        re.IGNORECASE,
    ),
]
_ASSIGNEE_PATTERNS = [
    re.compile(
        r"(?:giao cho|giao|phân công cho|phân công|đề nghị|yêu cầu)\s+"
        r"([^,.;:]{2,60}?)\s+"
        r"(?:thực hiện|báo cáo|hoàn thành|triển khai|chủ trì|phụ trách|"
        r"rà soát|kiểm tra|gửi|nộp|lập|chuẩn bị|xây dựng)",
        re.IGNORECASE,
    ),
    re.compile(
        r"([^,.;:]{2,60}?)\s+(?:chịu trách nhiệm|phụ trách chính|phụ trách)\b",
        re.IGNORECASE,
    ),
]


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).strip()
    text = re.sub(r"\s+", " ", text)
    return text


def _sentence(text: str) -> str:
    text = _normalize(text)
    if text and text[-1] not in ".!?…":
        text += "."
    if text:
        text = text[0].upper() + text[1:]
    return text


def extract_deadline(text: str) -> str:
    for pattern in _DEADLINE_PATTERNS:
        match = pattern.search(text)
        if match:
            return _normalize(match.group(0))
    return ""


def extract_assignee(text: str, participants: list[str]) -> str:
    lowered = text.lower()
    for name in participants:
        clean = name.strip()
        if clean and clean.lower() in lowered and _ACTION_RE.search(text):
            return clean
    for pattern in _ASSIGNEE_PATTERNS:
        match = pattern.search(text)
        if match:
            candidate = _normalize(match.group(1))
            candidate = re.sub(
                r"^(cho|việc|nhiệm vụ)\s+", "", candidate, flags=re.IGNORECASE
            )
            if 2 <= len(candidate) <= 60:
                return candidate[0].upper() + candidate[1:]
    return ""


def classify(text: str) -> set[str]:
    kinds: set[str] = set()
    if _DECISION_RE.search(text):
        kinds.add("decision")
    if _ACTION_RE.search(text):
        kinds.add("action")
    if _ISSUE_RE.search(text):
        kinds.add("issue")
    if _QUESTION_RE.search(text):
        kinds.add("question")
    return kinds


# Cache phân tích từng câu: biên bản dựng lại mỗi vài giây trong lúc
# họp, quét regex phân loại/làm sạch lại toàn bộ 500 câu tốn >100ms
# trên máy này (máy yếu nhân 3-5 lần) và chạy trên luồng giao diện
# làm toàn bộ app đứng hình. Câu không đổi thì dùng lại kết quả cũ;
# khóa gồm id + nội dung nên sửa chữ là tự tính lại.
_SEGMENT_CACHE: dict = {}
_SEGMENT_CACHE_MAX = 4000


def _cached_segment_analysis(seg) -> tuple:
    key = (seg.id, hash(seg.text))
    hit = _SEGMENT_CACHE.get(key)
    if hit is not None:
        return hit
    kinds = classify(seg.text)
    clean = _sentence(seg.text)
    units = []
    for unit in _split_units(seg.text):
        cleaned = _clean_unit(unit)
        if cleaned:
            units.append(cleaned)
    result = (kinds, clean, units)
    if len(_SEGMENT_CACHE) >= _SEGMENT_CACHE_MAX:
        _SEGMENT_CACHE.clear()
    _SEGMENT_CACHE[key] = result
    return result


@dataclass
class LiveMinutes:
    """Ảnh chụp biên bản trực tiếp tại một thời điểm của cuộc họp."""

    decisions: list[Decision] = field(default_factory=list)
    actions: list[ActionItem] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    highlights: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.decisions or self.actions or self.issues)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = re.sub(r"[^\w\s]", "", item.lower()).strip()
        if key and key not in seen:
            seen.add(key)
            result.append(item)
    return result


def build_live_minutes(meeting: Meeting) -> LiveMinutes:
    """Dựng lại biên bản trực tiếp từ toàn bộ đoạn đã chuyển.

    Việc dựng lại từ đầu mỗi lần có câu mới giúp biên bản luôn khớp với
    transcript sau khi người dùng sửa chữ hoặc đổi người nói.
    """
    live = LiveMinutes()
    decision_texts: list[str] = []
    issue_texts: list[str] = []
    question_texts: list[str] = []
    seen_action_keys: set[str] = set()

    for seg in meeting.segments:
        if seg.kind == "bookmark":
            live.highlights.append(
                f"[{format_clock(seg.start)}] {seg.text or 'Mốc quan trọng'}"
            )
            continue
        if seg.kind != "speech" or not seg.text.strip():
            continue
        kinds, clean, _units = _cached_segment_analysis(seg)
        if "decision" in kinds:
            decision_texts.append(clean)
            live.decisions.append(Decision(clean, seg.id))
        if "action" in kinds:
            action = ActionItem(
                text=clean,
                assignee=extract_assignee(seg.text, meeting.participants),
                deadline=extract_deadline(seg.text),
                source_segment_id=seg.id,
            )
            if action.key not in seen_action_keys:
                seen_action_keys.add(action.key)
                live.actions.append(action)
        if "issue" in kinds:
            issue_texts.append(clean)
        if "question" in kinds:
            question_texts.append(clean)

    # Khử trùng quyết định/vấn đề/câu hỏi nhưng giữ liên kết đoạn nguồn.
    unique_decisions: list[Decision] = []
    seen: set[str] = set()
    for decision in live.decisions:
        key = decision.text.lower()
        if key not in seen:
            seen.add(key)
            unique_decisions.append(decision)
    live.decisions = unique_decisions
    live.issues = _dedupe(issue_texts)
    live.questions = _dedupe(question_texts)
    return live


# Từ đệm/lặp mở đầu câu nói thường gặp trong bản chép lời; bỏ khi đưa
# vào biên bản để câu gọn, đúng văn phong hành chính.
_FILLER_PREFIX_RE = re.compile(
    r"^(?:à|ừ|ờ|ừm|à thì|thì|thế thì|vậy thì|nói chung là|tức là|"
    r"kiểu như|như là|đấy|đó|nhé|nha)[,\s]+",
    re.IGNORECASE,
)
_KEYWORD_RE = re.compile(
    r"(quyết định|thống nhất|kết luận|giao|phân công|đề nghị|yêu cầu|"
    r"kiến nghị|đề xuất|khó khăn|vướng mắc|đánh giá|kiểm tra|rà soát|"
    r"kế hoạch|mục tiêu|chỉ tiêu|tiến độ|thời hạn|báo cáo|triển khai|"
    r"thực hiện|chứng nhận|cấp phép|quy định|nghị định|thông tư|luật)",
    re.IGNORECASE,
)


def _clean_unit(text: str) -> str:
    """Chuẩn hóa một đơn vị câu: bỏ từ đệm đầu câu, viết hoa, chấm cuối."""
    text = _normalize(text).strip(" ,;")
    previous = None
    while previous != text:
        previous = text
        text = _FILLER_PREFIX_RE.sub("", text).strip(" ,;")
    return _sentence(text) if text else ""


def _split_units(text: str) -> list[str]:
    """Tách lời phát biểu thành đơn vị câu vừa phải để chọn lọc.

    Câu quá dài (bản chép lời thường là một đoạn dài không dấu chấm)
    được tách theo mệnh đề rồi gom lại tối đa khoảng 35 từ, tránh việc
    biên bản chép nguyên văn cả đoạn dài.
    """
    units: list[str] = []
    for sentence in re.split(r"(?<=[.!?…])\s+", _normalize(text)):
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(sentence.split()) <= 45:
            units.append(sentence)
            continue
        current: list[str] = []
        current_words = 0
        for clause in re.split(r"[,;]\s+", sentence):
            clause = clause.strip()
            if not clause:
                continue
            clause_words = len(clause.split())
            if current and current_words + clause_words > 35:
                units.append(", ".join(current))
                current, current_words = [], 0
            current.append(clause)
            current_words += clause_words
        if current:
            units.append(", ".join(current))
    return units


# Điểm câu + tập từ cũng cache theo nội dung: _select_units chấm
# điểm MỌI câu mỗi lần dựng biên bản (regex classify + từ khóa),
# đây mới là phần nặng nhất khi họp dài (đo được ~80% thời gian).
_SCORE_CACHE: dict = {}
_WORD_SET_CACHE: dict = {}


def _unit_score(text: str) -> int:
    key = hash(text)
    hit = _SCORE_CACHE.get(key)
    if hit is not None:
        return hit
    words = len(text.split())
    score = 4 * len(classify(text))
    score += min(3, len(_KEYWORD_RE.findall(text)))
    if re.search(r"\d", text):
        score += 2
    if 10 <= words <= 40:
        score += 2
    elif words < 6:
        score -= 3
    if len(_SCORE_CACHE) >= _SEGMENT_CACHE_MAX:
        _SCORE_CACHE.clear()
    _SCORE_CACHE[key] = score
    return score


def _word_set(text: str) -> set[str]:
    key = hash(text)
    hit = _WORD_SET_CACHE.get(key)
    if hit is None:
        hit = set(re.findall(r"\w+", text.lower()))
        if len(_WORD_SET_CACHE) >= _SEGMENT_CACHE_MAX:
            _WORD_SET_CACHE.clear()
        _WORD_SET_CACHE[key] = hit
    return hit


def _too_similar(text: str, chosen: list[str]) -> bool:
    """Câu gần trùng với câu đã chọn (lặp ý) thì bỏ."""
    words = _word_set(text)
    if not words:
        return True
    for other in chosen:
        other_words = _word_set(other)
        if not other_words:
            continue
        overlap = len(words & other_words) / min(len(words), len(other_words))
        if overlap >= 0.8:
            return True
    return False


def _select_units(
    units: list[tuple[int, str]], max_units: int, max_chars: int
) -> list[str]:
    """Chọn các đơn vị câu quan trọng nhất, giữ thứ tự phát biểu.

    units: danh sách (thứ tự gốc, câu đã làm sạch). Khử câu lặp/gần
    trùng và giới hạn tổng độ dài để biên bản là bản tóm tắt, không
    phải bản chép nguyên văn.
    """
    scored = sorted(
        units, key=lambda item: (-_unit_score(item[1]), item[0]))
    chosen: list[tuple[int, str]] = []
    total_chars = 0
    for index, text in scored:
        if len(chosen) >= max_units:
            break
        if _too_similar(text, [item[1] for item in chosen]):
            continue
        if chosen and total_chars + len(text) > max_chars:
            continue
        chosen.append((index, text))
        total_chars += len(text)
    chosen.sort(key=lambda item: item[0])
    return [item[1] for item in chosen]


def extractive_summary(meeting: Meeting, max_sentences: int = 3) -> list[str]:
    """Tóm tắt nội dung chính (diễn biến) khi chưa dùng AI.

    Chỉ chọn vài câu/mệnh đề trọng tâm (quyết định, việc cần làm, số
    liệu, quy định) đã bỏ từ đệm và khử lặp, thay vì chép lại toàn bộ
    bản chép lời.
    """
    units: list[tuple[int, str]] = []
    index = 0
    for seg in meeting.speech_segments:
        for clean in _cached_segment_analysis(seg)[2]:
            if len(clean.split()) >= 6:
                units.append((index, clean))
            index += 1
    return _select_units(units, max_sentences, max_chars=650)


def speaker_opinions(
    meeting: Meeting,
    max_sentences_per_speaker: int = 2,
    max_chars_per_speaker: int = 420,
    exclude: set[str] | None = None,
) -> list[tuple[str, list[str]]]:
    """Ý kiến phát biểu gộp theo từng người, đã cô đọng.

    Mỗi người một mục: chọn các câu trọng tâm của người đó, bỏ từ đệm,
    khử câu lặp, không kèm mốc thời gian và không đổ nguyên văn toàn
    bộ lời phát biểu vào biên bản. Câu đã nằm trong phần tóm tắt nội
    dung chính (exclude) không lặp lại ở phần ý kiến.
    """
    order: list[str] = []
    by_speaker: dict[str, list[tuple[int, str]]] = {}
    index = 0
    for seg in meeting.speech_segments:
        speaker = (seg.speaker or "Chưa xác định").strip() or "Chưa xác định"
        if speaker not in by_speaker:
            by_speaker[speaker] = []
            order.append(speaker)
        for clean in _cached_segment_analysis(seg)[2]:
            if len(clean.split()) >= 4:
                by_speaker[speaker].append((index, clean))
            index += 1
    excluded = exclude or set()
    result: list[tuple[str, list[str]]] = []
    for speaker in order:
        units = [item for item in by_speaker[speaker]
                 if item[1] not in excluded]
        selected = _select_units(
            units,
            max_sentences_per_speaker,
            max_chars_per_speaker,
        )
        if not selected and by_speaker[speaker]:
            # Mọi câu của người này đã nằm trong tóm tắt: vẫn giữ một
            # câu đại diện để ý kiến của họ không biến mất khỏi biên bản.
            selected = [by_speaker[speaker][0][1]]
        if selected:
            result.append((speaker, selected))
    return result


def _date_line(meeting: Meeting, place: str) -> str:
    when = meeting.started_at or meeting.created_at
    moment = datetime.fromtimestamp(when)
    return (
        f"{place}, ngày {moment.day} tháng {moment.month} năm {moment.year}"
    )


def render_minutes_text(
    meeting: Meeting,
    organization: str = "",
    place: str = "TP. Hồ Chí Minh",
    include_transcript: bool = True,
    discussion_override: str = "",
    conclusion_override: str = "",
) -> str:
    """Kết xuất biên bản dạng văn bản theo thể thức hành chính."""
    if meeting.summary_override.strip():
        return meeting.summary_override.strip() + "\n"

    template = TEMPLATES.get(meeting.template, TEMPLATES["giao_ban"])
    live = build_live_minutes(meeting)
    summary = extractive_summary(meeting)
    when = meeting.started_at or meeting.created_at
    moment = datetime.fromtimestamp(when)

    lines: list[str] = []
    if organization:
        lines.append(organization.upper())
    lines += [
        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM",
        "Độc lập - Tự do - Hạnh phúc",
        "",
        _date_line(meeting, place),
        "",
        template["title"],
    ]
    if template["subtitle"]:
        lines.append(template["subtitle"])
    if meeting.title and meeting.title != "Cuộc họp mới":
        lines.append(f"Về việc: {meeting.title}")
    lines.append("")

    lines.append("I. THÔNG TIN CUỘC HỌP")
    lines.append(
        f"- Thời gian: {moment:%H} giờ {moment:%M} phút, ngày {moment:%d/%m/%Y}"
        + (
            f" (thời lượng ghi âm {format_clock(meeting.duration_sec)})"
            if meeting.duration_sec
            else ""
        )
    )
    if meeting.location:
        lines.append(f"- Địa điểm: {meeting.location}")
    if meeting.chair:
        lines.append(f"- Chủ trì: {meeting.chair}")
    if meeting.secretary:
        lines.append(f"- Thư ký: {meeting.secretary}")
    if meeting.participants:
        lines.append("- Thành phần tham dự:")
        lines += [f"  + {name}" for name in meeting.participants]
    lines.append("")

    if meeting.agenda:
        lines.append("II. NỘI DUNG CHƯƠNG TRÌNH")
        lines += [f"{i}. {item}" for i, item in enumerate(meeting.agenda, 1)]
        lines.append("")

    section = "III" if meeting.agenda else "II"
    lines.append(f"{section}. DIỄN BIẾN CUỘC HỌP")
    if discussion_override.strip():
        # Bản AI viết lại đã gồm "1. Tóm tắt..." và "2. Ý kiến phát biểu"
        # gộp theo người nói; dùng nguyên cấu trúc đó.
        lines.append(discussion_override.strip())
        lines.append("")
    else:
        lines.append("1. Tóm tắt nội dung chính:")
        if summary:
            lines += [f"- {item}" for item in summary]
        else:
            lines.append("- (chưa ghi nhận)")
        for seg in meeting.segments:
            if seg.kind == "bookmark" and seg.text.strip():
                lines.append(f"- Mốc quan trọng: {_sentence(seg.text)}")
            elif seg.kind == "note" and seg.text.strip():
                lines.append(
                    f"- Ghi chú của thư ký: {_sentence(seg.text)}")
        lines.append("")
        if include_transcript and meeting.speech_segments:
            lines.append("2. Ý kiến phát biểu:")
            opinions = speaker_opinions(meeting, exclude=set(summary))
            if opinions:
                for speaker, sentences in opinions:
                    lines.append(f"- {speaker}: {' '.join(sentences)}")
            else:
                lines.append("- (chưa ghi nhận)")
            lines.append("")

    next_section = "IV" if meeting.agenda else "III"
    lines.append(f"{next_section}. KẾT LUẬN VÀ PHÂN CÔNG THỰC HIỆN")
    if conclusion_override.strip():
        # AI chỉ ghi kết luận/phân công thật sự được nêu trong cuộc họp;
        # không kèm thêm phần bóc tách theo luật để tránh trùng lặp.
        lines.append(conclusion_override.strip())
        lines.append("")
        lines.append(
            "Cuộc họp kết thúc, biên bản được lập và thông qua trước toàn thể "
            "thành phần tham dự./."
        )
        lines.append("")
        lines.append("THƯ KÝ\t\t\t\tCHỦ TRÌ")
        lines.append(f"{meeting.secretary}\t\t\t\t{meeting.chair}")
        lines.append("")
        lines.append("Nơi nhận:")
        lines.append("- Thành phần tham dự;")
        lines.append("- Lưu: VT.")
        return "\n".join(lines) + "\n"
    if live.decisions:
        lines.append("1. Các nội dung đã thống nhất/quyết định:")
        lines += [f"- {d.text}" for d in live.decisions]
    else:
        lines.append("1. Các nội dung đã thống nhất/quyết định: (chưa ghi nhận)")
    if live.actions:
        lines.append("2. Phân công thực hiện:")
        for i, action in enumerate(live.actions, 1):
            suffix = ""
            if action.assignee:
                suffix += f" Người thực hiện: {action.assignee}."
            if action.deadline:
                suffix += f" Thời hạn: {action.deadline}."
            lines.append(f"   {i}. {action.text}{suffix}")
    else:
        lines.append("2. Phân công thực hiện: (chưa ghi nhận)")
    if live.issues:
        lines.append("3. Khó khăn, vướng mắc và kiến nghị:")
        lines += [f"- {item}" for item in live.issues]
    if live.questions:
        lines.append("4. Nội dung cần làm rõ thêm:")
        lines += [f"- {item}" for item in live.questions]
    lines.append("")
    lines.append(
        "Cuộc họp kết thúc, biên bản được lập và thông qua trước toàn thể "
        "thành phần tham dự./."
    )
    lines.append("")
    lines.append("THƯ KÝ\t\t\t\tCHỦ TRÌ")
    lines.append(f"{meeting.secretary}\t\t\t\t{meeting.chair}")
    lines.append("")
    lines.append("Nơi nhận:")
    lines.append("- Thành phần tham dự;")
    lines.append("- Lưu: VT.")
    return "\n".join(lines) + "\n"


class RewriteCancelled(Exception):
    """Người dùng hủy viết lại biên bản."""


def chunk_transcript(meeting: Meeting,
                     max_words: int = 400) -> list[str]:
    """Chia transcript thành đoạn khoảng max_words từ, giữ nhãn người nói."""
    chunks: list[str] = []
    lines: list[str] = []
    words = 0
    current_speaker: Optional[str] = None
    for seg in meeting.segments:
        if seg.kind == "note" and seg.text.strip():
            lines.append(f"(Ghi chú của thư ký: {seg.text.strip()})")
            continue
        if seg.kind != "speech" or not seg.text.strip():
            continue
        seg_words = len(seg.text.split())
        if lines and words + seg_words > max_words:
            chunks.append("\n".join(lines))
            lines, words, current_speaker = [], 0, None
        if seg.speaker != current_speaker:
            current_speaker = seg.speaker
            lines.append(f"{seg.speaker}: {seg.text.strip()}")
        else:
            lines.append(seg.text.strip())
        words += seg_words
    if lines:
        chunks.append("\n".join(lines))
    return chunks


_REWRITE_RULES = (
    "Yêu cầu bắt buộc:\n"
    "- TÓM TẮT, không chép nguyên văn bản chép lời: cô đọng thành các ý "
    "chính bằng văn phong hành chính trang trọng, mạch lạc. Độ dài phần "
    "diễn biến tối đa khoảng 1/3 bản chép lời.\n"
    "- Bỏ từ đệm, câu lặp, ý nói vòng; sửa lỗi chính tả do nhận diện "
    "giọng nói nhưng không đổi ý người phát biểu.\n"
    "- Giữ nguyên chính xác mọi số liệu, tên riêng, tên cơ quan, ngày "
    "tháng, số hiệu văn bản; tuyệt đối không bịa thêm thông tin, không "
    "suy diễn ngoài nội dung đã nói.\n"
    "- Không ghi mốc thời gian dạng [00:12] trong biên bản.\n"
    "- Kết luận và phân công thực hiện CHỈ ghi khi cuộc họp thật sự nêu "
    "rõ (chủ trì kết luận, thống nhất, giao việc cho người/đơn vị cụ "
    "thể); không tự suy ra từ ý kiến thảo luận. Không có thì ghi "
    "\"(chưa ghi nhận)\".\n"
    "- Chỉ trả về nội dung biên bản bằng tiếng Việt, không giải thích, "
    "không trình bày quá trình suy nghĩ.\n"
)

_DISCUSSION_FORMAT = (
    "Trả về đúng định dạng sau, không thêm tiêu đề khác:\n"
    "===DIEN_BIEN===\n"
    "1. Tóm tắt nội dung chính:\n"
    "- (mỗi gạch đầu dòng là một ý chính đã chắt lọc của cuộc họp, "
    "không phải câu chép nguyên văn)\n"
    "2. Ý kiến phát biểu:\n"
    "- Tên người nói: (ý kiến của người đó đã tóm tắt cô đọng, gộp mọi "
    "lượt phát biểu của cùng một người vào một mục duy nhất; mỗi người "
    "chỉ xuất hiện một lần)\n"
    "===KET_LUAN===\n"
    "1. Các nội dung đã thống nhất/quyết định: (chỉ ghi nội dung thật "
    "sự được thống nhất/quyết định; không có thì ghi \"(chưa ghi nhận)\")\n"
    "2. Phân công thực hiện: (chỉ ghi việc thật sự được giao, kèm người "
    "thực hiện và thời hạn nếu có nêu; không có thì ghi "
    "\"(chưa ghi nhận)\")\n"
    "3. Khó khăn, vướng mắc và kiến nghị: (chỉ ghi khi có nêu; không có "
    "thì bỏ qua mục này)\n"
)


def build_discussion_prompt(meeting: Meeting, source: str,
                            is_notes: bool = False) -> str:
    """Prompt viết phần diễn biến + kết luận của biên bản từ chép lời.

    source là bản chép lời toàn cuộc họp, hoặc ghi chú chắt lọc từng
    phần (is_notes=True) khi cuộc họp dài phải chia đoạn.
    """
    source_label = (
        "ghi chú chắt lọc theo từng phần của cuộc họp" if is_notes
        else "bản chép lời cuộc họp")
    return (
        "Bạn là thư ký cuộc họp tại cơ quan hành chính Việt Nam. Dưới đây "
        f"là {source_label} \"{meeting.title}\". Hãy viết phần diễn biến "
        "và kết luận của biên bản họp khớp đúng nội dung đã ghi âm: diễn "
        "biến là các ý chính đã chắt lọc, ý kiến phát biểu tóm tắt theo "
        "từng người (ai nói gì), kết luận/phân công chỉ khi thật sự được "
        "nêu.\n"
        + _REWRITE_RULES
        + _DISCUSSION_FORMAT
        + f"\nNội dung nguồn:\n{source}\n/no_think"
    )


def build_chunk_prompt(meeting: Meeting, chunk: str,
                       index: int, total: int) -> str:
    """Prompt chắt lọc một phần chép lời thành ghi chú để tổng hợp sau.

    Cuộc họp dài được chia đoạn: mỗi đoạn chỉ trích ý chính, ý kiến
    theo người nói và kết luận/phân công thật sự nêu, rồi bước tổng
    hợp cuối mới viết biên bản hoàn chỉnh — tránh chép nguyên văn
    từng đoạn nối lại với nhau.
    """
    return (
        "Bạn là thư ký cuộc họp tại cơ quan hành chính Việt Nam. Dưới đây "
        f"là phần {index}/{total} của bản chép lời cuộc họp "
        f"\"{meeting.title}\". Hãy chắt lọc phần này thành ghi chú ngắn "
        "gọn để tổng hợp biên bản, KHÔNG chép nguyên văn.\n"
        + _REWRITE_RULES
        + "Trả về đúng 3 mục:\n"
        "Ý CHÍNH: các ý chính của phần này, mỗi ý một gạch đầu dòng.\n"
        "Ý KIẾN THEO NGƯỜI: mỗi người một gạch đầu dòng dạng "
        "\"- Tên người nói: ý kiến đã tóm tắt\".\n"
        "KẾT LUẬN/PHÂN CÔNG: chỉ ghi điều thật sự được thống nhất hoặc "
        "giao việc trong phần này, kèm người thực hiện/thời hạn nếu có "
        "nêu; không có thì ghi \"(chưa ghi nhận)\".\n"
        f"\nBản chép lời phần {index}/{total}:\n{chunk}\n/no_think"
    )


def build_incremental_prompt(meeting: Meeting, current_minutes: str,
                             new_text: str) -> str:
    """Prompt cập nhật tăng dần: biên bản hiện tại + chỉ câu mới.

    Thay vì gửi lại toàn bộ chép lời mỗi lượt tự viết lại (chậm, tốn
    hạn mức), AI nhận bản biên bản đang có và phần phát biểu mới nhất,
    trả về bản diễn biến/kết luận đã cập nhật đầy đủ theo cùng dấu mốc
    ===DIEN_BIEN===/===KET_LUAN=== để app thay vào cột phải ngay.
    """
    return (
        "Bạn là thư ký cuộc họp tại cơ quan hành chính Việt Nam. Dưới "
        f"đây là biên bản đang viết dở của cuộc họp \"{meeting.title}\" "
        "và phần phát biểu MỚI NHẤT vừa diễn ra. Hãy cập nhật biên bản: "
        "gộp ý mới vào đúng mục (ý chính, ý kiến theo từng người, kết "
        "luận/phân công), giữ nguyên mọi nội dung đúng đã có, không lặp "
        "ý, không chép nguyên văn câu mới.\n"
        + _REWRITE_RULES
        + _DISCUSSION_FORMAT
        + f"\nBiên bản hiện tại:\n{current_minutes.strip()}\n"
        + f"\nPhần phát biểu mới:\n{new_text.strip()}\n/no_think"
    )


def split_rewrite_output(text: str) -> tuple[str, str]:
    """Tách kết quả AI thành (diễn biến, kết luận) theo dấu mốc.

    AI không trả đúng dấu mốc thì coi toàn bộ là phần diễn biến và để
    phần kết luận bóc tách theo luật như cũ.
    """
    cleaned = (text or "").strip()
    discussion_marker = "===DIEN_BIEN==="
    conclusion_marker = "===KET_LUAN==="
    if conclusion_marker in cleaned:
        discussion, _, conclusion = cleaned.partition(conclusion_marker)
        discussion = discussion.replace(discussion_marker, "").strip()
        conclusion = conclusion.strip()
        # Bỏ mốc thời gian nếu AI vẫn chèn vào.
        discussion = re.sub(r"\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", discussion)
        conclusion = re.sub(r"\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", conclusion)
        return discussion, conclusion
    cleaned = cleaned.replace(discussion_marker, "").strip()
    cleaned = re.sub(r"\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", cleaned)
    return cleaned, ""
