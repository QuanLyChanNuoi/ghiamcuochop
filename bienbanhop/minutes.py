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
        kinds = classify(seg.text)
        clean = _sentence(seg.text)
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


def extractive_summary(meeting: Meeting, max_sentences: int = 6) -> list[str]:
    """Tóm tắt trích xuất cục bộ: chọn câu chứa quyết định/việc/số liệu."""
    scored: list[tuple[int, int, str]] = []
    for index, seg in enumerate(meeting.speech_segments):
        text = _normalize(seg.text)
        words = len(text.split())
        if words < 6:
            continue
        score = 0
        kinds = classify(text)
        score += 4 * len(kinds)
        if re.search(r"\d", text):
            score += 2
        if 10 <= words <= 45:
            score += 2
        scored.append((score, index, _sentence(text)))
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen = sorted(scored[:max_sentences], key=lambda item: item[1])
    return _dedupe([item[2] for item in chosen])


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
        lines.append(discussion_override.strip())
        lines.append("")
    elif summary:
        lines.append("1. Tóm tắt nội dung chính:")
        lines += [f"- {item}" for item in summary]
        lines.append("")
    if (include_transcript and meeting.speech_segments
            and not discussion_override.strip()):
        lines.append("2. Ý kiến phát biểu:")
        current_speaker = None
        for seg in meeting.segments:
            if seg.kind == "bookmark":
                lines.append(
                    f"   ★ [{format_clock(seg.start)}] {seg.text or 'Mốc quan trọng'}"
                )
            elif seg.kind == "note":
                lines.append(f"   (Ghi chú {format_clock(seg.start)}: {seg.text})")
            elif seg.text.strip():
                if seg.speaker != current_speaker:
                    current_speaker = seg.speaker
                    lines.append(f"- {seg.speaker}:")
                lines.append(
                    f"  [{format_clock(seg.start)}] {_sentence(seg.text)}"
                )
        lines.append("")

    next_section = "IV" if meeting.agenda else "III"
    lines.append(f"{next_section}. KẾT LUẬN VÀ PHÂN CÔNG THỰC HIỆN")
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


def build_chunk_prompt(meeting: Meeting, chunk: str,
                       index: int, total: int) -> str:
    return (
        "Bạn là thư ký cuộc họp tại cơ quan hành chính Việt Nam. Dưới đây là "
        f"phần {index}/{total} của bản chép lời cuộc họp \"{meeting.title}\". "
        "Hãy viết lại phần này thành các đoạn văn biên bản mạch lạc, trang "
        "trọng, đúng văn phong hành chính.\n"
        "Yêu cầu bắt buộc:\n"
        "- Giữ nguyên mọi số liệu, tên riêng, ngày tháng, tên cơ quan; tuyệt "
        "đối không bịa thêm thông tin.\n"
        "- Sửa lỗi chính tả do nhận diện giọng nói, bỏ từ đệm, câu lặp, "
        "không đổi ý người phát biểu.\n"
        "- Mỗi lượt phát biểu bắt đầu bằng \"- Tên người nói:\" rồi đến nội "
        "dung đã viết lại.\n"
        "- Chỉ trả về nội dung đã viết lại bằng tiếng Việt, không tiêu đề, "
        "không giải thích, không trình bày quá trình suy nghĩ.\n\n"
        f"Bản chép lời:\n{chunk}\n/no_think"
    )
