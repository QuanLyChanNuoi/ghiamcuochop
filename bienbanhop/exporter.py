"""Xuất biên bản: Word đúng thể thức hành chính, TXT/Markdown/SRT/JSON/CSV."""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime

from .minutes import (
    TEMPLATES,
    build_live_minutes,
    extractive_summary,
    render_minutes_text,
    speaker_opinions,
)
from .models import Meeting, format_clock


def safe_filename(title: str, fallback: str = "bien-ban-hop") -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "-", (title or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" .-")
    return (name or fallback)[:80]


def default_export_name(meeting: Meeting, extension: str) -> str:
    stamp = datetime.fromtimestamp(meeting.created_at).strftime("%Y%m%d-%H%M")
    return f"{safe_filename(meeting.title)}-{stamp}.{extension}"


def export_text(meeting: Meeting, path: str, organization: str, place: str) -> str:
    content = render_minutes_text(meeting, organization, place)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)
    return path


def export_markdown(meeting: Meeting, path: str, organization: str,
                    place: str) -> str:
    live = build_live_minutes(meeting)
    lines = [f"# {meeting.title}", ""]
    when = datetime.fromtimestamp(meeting.started_at or meeting.created_at)
    lines.append(f"- **Thời gian:** {when.strftime('%H:%M %d/%m/%Y')}")
    if meeting.location:
        lines.append(f"- **Địa điểm:** {meeting.location}")
    if meeting.chair:
        lines.append(f"- **Chủ trì:** {meeting.chair}")
    if meeting.participants:
        lines.append(f"- **Thành phần:** {', '.join(meeting.participants)}")
    lines += ["", "## Tóm tắt", ""]
    lines += [f"- {item}" for item in extractive_summary(meeting)] or ["- (chưa có)"]
    lines += ["", "## Quyết định / nội dung thống nhất", ""]
    lines += [f"- {d.text}" for d in live.decisions] or ["- (chưa ghi nhận)"]
    lines += ["", "## Việc cần làm", ""]
    if live.actions:
        lines += ["| Việc cần làm | Người thực hiện | Thời hạn |", "|---|---|---|"]
        for action in live.actions:
            lines.append(
                f"| {action.text} | {action.assignee} | {action.deadline} |"
            )
    else:
        lines.append("- (chưa ghi nhận)")
    if live.issues:
        lines += ["", "## Khó khăn, vướng mắc", ""]
        lines += [f"- {item}" for item in live.issues]
    lines += ["", "## Toàn văn phát biểu", ""]
    for seg in meeting.segments:
        if seg.kind == "speech" and seg.text.strip():
            lines.append(
                f"**[{format_clock(seg.start)}] {seg.speaker}:** {seg.text}"
            )
            lines.append("")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def _srt_time(seconds: float) -> str:
    total_ms = int(max(0.0, seconds) * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def export_srt(meeting: Meeting, path: str) -> str:
    blocks = []
    index = 1
    for seg in meeting.speech_segments:
        end = max(seg.end, seg.start + 0.5)
        blocks.append(
            f"{index}\n{_srt_time(seg.start)} --> {_srt_time(end)}\n"
            f"{seg.speaker}: {seg.text}\n"
        )
        index += 1
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(blocks))
    return path


def export_json(meeting: Meeting, path: str) -> str:
    live = build_live_minutes(meeting)
    data = {
        "id": meeting.id,
        "title": meeting.title,
        "template": meeting.template,
        "location": meeting.location,
        "chair": meeting.chair,
        "secretary": meeting.secretary,
        "participants": meeting.participants,
        "agenda": meeting.agenda,
        "duration_sec": meeting.duration_sec,
        "created_at": datetime.fromtimestamp(meeting.created_at).isoformat(),
        "segments": [seg.to_dict() for seg in meeting.segments],
        "decisions": [d.text for d in live.decisions],
        "actions": [
            {
                "text": a.text,
                "assignee": a.assignee,
                "deadline": a.deadline,
                "done": a.done,
            }
            for a in live.actions
        ],
        "issues": live.issues,
        "summary": extractive_summary(meeting),
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    return path


def export_actions_csv(meeting: Meeting, path: str) -> str:
    live = build_live_minutes(meeting)
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["STT", "Nội dung việc cần làm", "Người thực hiện",
                         "Thời hạn", "Trạng thái"])
        for i, action in enumerate(live.actions, 1):
            writer.writerow([
                i, action.text, action.assignee, action.deadline,
                "Đã xong" if action.done else "Chưa xong",
            ])
    return path


def export_docx(meeting: Meeting, path: str, organization: str,
                place: str) -> str:
    """Word A4 thể thức hành chính: quốc hiệu, tiêu ngữ, chữ ký hai bên."""
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, Pt
    except ImportError as exc:
        raise RuntimeError(
            "Thiếu thư viện python-docx. Hãy cài lại ứng dụng bản mới nhất."
        ) from exc

    if meeting.summary_override.strip():
        document = Document()
        _setup_page(document, Cm)
        for line in meeting.summary_override.strip().splitlines():
            para = document.add_paragraph(line)
            _style_para(para, Pt, size=13)
        document.save(path)
        return path

    template = TEMPLATES.get(meeting.template, TEMPLATES["giao_ban"])
    live = build_live_minutes(meeting)
    summary = extractive_summary(meeting)
    when = datetime.fromtimestamp(meeting.started_at or meeting.created_at)

    document = Document()
    _setup_page(document, Cm)

    # Đầu văn bản: cơ quan (trái) - quốc hiệu, tiêu ngữ (phải)
    header = document.add_table(rows=1, cols=2)
    header.autofit = True
    left, right = header.rows[0].cells
    _cell_text(left, organization.upper(), Pt, bold=True, size=12,
               align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(left, "Số:      /BB-.......", Pt, size=12,
               align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(right, "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", Pt, bold=True,
               size=12, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(right, "Độc lập - Tự do - Hạnh phúc", Pt, bold=True, size=13,
               align=WD_ALIGN_PARAGRAPH.CENTER, underline=True)
    date_para = document.add_paragraph(
        f"{place}, ngày {when.day} tháng {when.month} năm {when.year}"
    )
    date_para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _style_para(date_para, Pt, size=13, italic=True)

    title = document.add_paragraph(template["title"])
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _style_para(title, Pt, size=16, bold=True, space_before=12)
    if template["subtitle"]:
        sub = document.add_paragraph(template["subtitle"])
        sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _style_para(sub, Pt, size=14, bold=True)
    if meeting.title and meeting.title != "Cuộc họp mới":
        about = document.add_paragraph(f"Về việc: {meeting.title}")
        about.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _style_para(about, Pt, size=13, italic=True)

    def heading(text: str) -> None:
        para = document.add_paragraph(text)
        _style_para(para, Pt, size=13, bold=True, space_before=10)

    def body(text: str, indent: float = 0.0) -> None:
        para = document.add_paragraph(text)
        para.paragraph_format.first_line_indent = Cm(indent)
        para.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        _style_para(para, Pt, size=13)

    heading("I. THÔNG TIN CUỘC HỌP")
    body(
        f"- Thời gian: {when:%H} giờ {when:%M} phút, ngày {when:%d/%m/%Y}"
        + (f"; thời lượng {format_clock(meeting.duration_sec)}"
           if meeting.duration_sec else "")
        + "."
    )
    if meeting.location:
        body(f"- Địa điểm: {meeting.location}.")
    if meeting.chair:
        body(f"- Chủ trì: {meeting.chair}.")
    if meeting.secretary:
        body(f"- Thư ký: {meeting.secretary}.")
    if meeting.participants:
        body("- Thành phần tham dự:")
        for name in meeting.participants:
            body(f"  + {name}")

    section_no = 2
    if meeting.agenda:
        heading("II. NỘI DUNG CHƯƠNG TRÌNH")
        for i, item in enumerate(meeting.agenda, 1):
            body(f"{i}. {item}")
        section_no = 3

    roman = {2: "II", 3: "III", 4: "IV"}
    heading(f"{roman[section_no]}. DIỄN BIẾN CUỘC HỌP")
    body("1. Tóm tắt nội dung chính:")
    if summary:
        for item in summary:
            body(f"- {item}", indent=0.5)
    else:
        body("- (chưa ghi nhận)", indent=0.5)
    for seg in meeting.segments:
        if seg.kind == "bookmark" and seg.text.strip():
            body(f"- Mốc quan trọng: {seg.text.strip()}", indent=0.5)
        elif seg.kind == "note" and seg.text.strip():
            body(f"- Ghi chú của thư ký: {seg.text.strip()}", indent=0.5)
    if meeting.speech_segments:
        body("2. Ý kiến phát biểu:")
        opinions = speaker_opinions(meeting, exclude=set(summary))
        if opinions:
            for speaker, sentences in opinions:
                body(f"- {speaker}: {' '.join(sentences)}", indent=0.5)
        else:
            body("- (chưa ghi nhận)", indent=0.5)

    heading(f"{roman[section_no + 1]}. KẾT LUẬN VÀ PHÂN CÔNG THỰC HIỆN")
    body("1. Các nội dung đã thống nhất/quyết định:")
    if live.decisions:
        for decision in live.decisions:
            body(f"- {decision.text}", indent=0.5)
    else:
        body("- (Chưa ghi nhận, bổ sung sau cuộc họp.)", indent=0.5)

    body("2. Phân công thực hiện:")
    if live.actions:
        table = document.add_table(rows=1, cols=4)
        table.style = "Table Grid"
        headers = ["STT", "Nội dung công việc", "Người thực hiện", "Thời hạn"]
        for cell, text in zip(table.rows[0].cells, headers):
            _cell_text(cell, text, Pt, bold=True, size=12,
                       align=WD_ALIGN_PARAGRAPH.CENTER)
        for i, action in enumerate(live.actions, 1):
            cells = table.add_row().cells
            _cell_text(cells[0], str(i), Pt, size=12,
                       align=WD_ALIGN_PARAGRAPH.CENTER)
            _cell_text(cells[1], action.text, Pt, size=12)
            _cell_text(cells[2], action.assignee, Pt, size=12)
            _cell_text(cells[3], action.deadline, Pt, size=12)
    else:
        body("- (Chưa ghi nhận, bổ sung sau cuộc họp.)", indent=0.5)

    if live.issues:
        body("3. Khó khăn, vướng mắc và kiến nghị:")
        for item in live.issues:
            body(f"- {item}", indent=0.5)
    if live.questions:
        body("4. Nội dung cần làm rõ thêm:")
        for item in live.questions:
            body(f"- {item}", indent=0.5)

    body(
        "Cuộc họp kết thúc, biên bản được lập và thông qua trước toàn thể "
        "thành phần tham dự./.",
        indent=1.0,
    )

    sign = document.add_table(rows=2, cols=2)
    _cell_text(sign.rows[0].cells[0], "THƯ KÝ", Pt, bold=True, size=13,
               align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(sign.rows[0].cells[1], "CHỦ TRÌ", Pt, bold=True, size=13,
               align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(sign.rows[1].cells[0], meeting.secretary, Pt, bold=True,
               size=13, align=WD_ALIGN_PARAGRAPH.CENTER)
    _cell_text(sign.rows[1].cells[1], meeting.chair, Pt, bold=True, size=13,
               align=WD_ALIGN_PARAGRAPH.CENTER)
    # Chừa khoảng trống ký tên giữa hai hàng.
    sign.rows[0].height = Cm(2.2)

    body("Nơi nhận:", indent=0)
    body("- Thành phần tham dự;", indent=0.5)
    body("- Lưu: VT.", indent=0.5)

    document.save(path)
    return path


def _setup_page(document, Cm) -> None:
    section = document.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(3.0)
    section.right_margin = Cm(2.0)
    style = document.styles["Normal"]
    style.font.name = "Times New Roman"
    from docx.shared import Pt

    style.font.size = Pt(13)
    style.paragraph_format.space_after = Pt(6)
    style.paragraph_format.line_spacing = 1.15


def _style_para(para, Pt, size=13, bold=False, italic=False, space_before=0):
    para.paragraph_format.space_before = Pt(space_before)
    para.paragraph_format.space_after = Pt(6)
    for run in para.runs:
        run.font.name = "Times New Roman"
        run.font.size = Pt(size)
        run.bold = bold
        run.italic = italic


def _cell_text(cell, text, Pt, bold=False, size=12, align=None, underline=False):
    if cell.paragraphs and cell.paragraphs[0].text:
        para = cell.add_paragraph()
    else:
        para = cell.paragraphs[0]
    run = para.add_run(text or "")
    run.font.name = "Times New Roman"
    run.font.size = Pt(size)
    run.bold = bold
    run.underline = underline
    if align is not None:
        para.alignment = align
    para.paragraph_format.space_after = Pt(2)


def export_meeting(meeting: Meeting, kind: str, directory: str,
                   organization: str, place: str) -> str:
    """Xuất theo định dạng, trả về đường dẫn file đã tạo."""
    os.makedirs(directory, exist_ok=True)
    extension = {
        "docx": "docx", "txt": "txt", "md": "md",
        "srt": "srt", "json": "json", "csv": "csv",
    }[kind]
    path = os.path.join(directory, default_export_name(meeting, extension))
    if kind == "docx":
        return export_docx(meeting, path, organization, place)
    if kind == "txt":
        return export_text(meeting, path, organization, place)
    if kind == "md":
        return export_markdown(meeting, path, organization, place)
    if kind == "srt":
        return export_srt(meeting, path)
    if kind == "json":
        return export_json(meeting, path)
    return export_actions_csv(meeting, path)
