"""Mô hình dữ liệu dùng chung cho Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:12]}"


def format_clock(seconds: float) -> str:
    """Định dạng thời lượng mm:ss hoặc hh:mm:ss khi họp dài hơn 1 giờ."""
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


@dataclass
class Segment:
    """Một câu/đoạn phát biểu đã chuyển thành văn bản."""

    start: float
    end: float
    speaker: str
    text: str
    kind: str = "speech"  # speech | note | bookmark
    confidence: float | None = None
    id: str = field(default_factory=lambda: new_id("seg_"))
    created_at: float = field(default_factory=time.time)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "speaker": self.speaker,
            "text": self.text,
            "kind": self.kind,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Segment":
        return cls(
            id=data.get("id") or new_id("seg_"),
            start=float(data.get("start", 0)),
            end=float(data.get("end", 0)),
            speaker=data.get("speaker") or "Chưa xác định",
            text=data.get("text") or "",
            kind=data.get("kind") or "speech",
            confidence=data.get("confidence"),
        )


@dataclass
class ActionItem:
    text: str
    assignee: str = ""
    deadline: str = ""
    source_segment_id: str = ""
    done: bool = False

    @property
    def key(self) -> str:
        return f"{self.assignee}|{self.deadline}|{self.text}".lower()


@dataclass
class Decision:
    text: str
    source_segment_id: str = ""


@dataclass
class Meeting:
    title: str = "Cuộc họp mới"
    template: str = "co_quan_doanh_nghiep"
    location: str = ""
    chair: str = ""
    secretary: str = ""
    participants: list[str] = field(default_factory=list)
    agenda: list[str] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    audio_path: str = ""
    duration_sec: float = 0.0
    status: str = "draft"  # draft | recording | interrupted | done
    summary_override: str = ""
    id: str = field(default_factory=lambda: new_id("hop_"))
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    ended_at: float | None = None

    @property
    def speech_segments(self) -> list[Segment]:
        return [s for s in self.segments if s.kind == "speech" and s.text.strip()]

    @property
    def word_count(self) -> int:
        return sum(len(s.text.split()) for s in self.speech_segments)

    def speaking_time(self) -> dict[str, float]:
        totals: dict[str, float] = {}
        for seg in self.speech_segments:
            totals[seg.speaker] = totals.get(seg.speaker, 0.0) + seg.duration
        return dict(sorted(totals.items(), key=lambda item: -item[1]))
