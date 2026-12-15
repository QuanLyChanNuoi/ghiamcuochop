"""Thư viện cuộc họp SQLite: tự lưu từng câu, chống mất dữ liệu.

Mỗi câu chuyển xong được ghi ngay xuống đĩa cùng file WAV ghi tăng dần,
nên mất điện hoặc app bị đóng đột ngột vẫn khôi phục được cuộc họp dở.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading

from .models import Meeting, Segment
from .settings import APP_HOME

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    template TEXT NOT NULL,
    location TEXT DEFAULT '',
    chair TEXT DEFAULT '',
    secretary TEXT DEFAULT '',
    participants_json TEXT DEFAULT '[]',
    agenda_json TEXT DEFAULT '[]',
    audio_path TEXT DEFAULT '',
    duration_sec REAL DEFAULT 0,
    status TEXT DEFAULT 'draft',
    summary_override TEXT DEFAULT '',
    created_at REAL NOT NULL,
    started_at REAL,
    ended_at REAL
);
CREATE TABLE IF NOT EXISTS segments (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    speaker TEXT NOT NULL,
    text TEXT NOT NULL,
    kind TEXT DEFAULT 'speech',
    confidence REAL
);
CREATE INDEX IF NOT EXISTS idx_segments_meeting ON segments(meeting_id, idx);
CREATE TABLE IF NOT EXISTS action_state (
    meeting_id TEXT NOT NULL,
    action_key TEXT NOT NULL,
    done INTEGER DEFAULT 0,
    PRIMARY KEY (meeting_id, action_key)
);
"""


class MeetingStore:
    def __init__(self, db_path: str | None = None) -> None:
        os.makedirs(APP_HOME, exist_ok=True)
        self.db_path = db_path or os.path.join(APP_HOME, "bienbanhop.db")
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- thư mục dữ liệu -------------------------------------------------
    @staticmethod
    def audio_dir() -> str:
        path = os.path.join(APP_HOME, "audio")
        os.makedirs(path, exist_ok=True)
        return path

    @staticmethod
    def export_dir() -> str:
        path = os.path.join(APP_HOME, "xuat-ban")
        os.makedirs(path, exist_ok=True)
        return path

    # -- cuộc họp ---------------------------------------------------------
    def save_meeting(self, meeting: Meeting) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO meetings (id, title, template, location, chair,
                    secretary, participants_json, agenda_json, audio_path,
                    duration_sec, status, summary_override, created_at,
                    started_at, ended_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title, template=excluded.template,
                    location=excluded.location, chair=excluded.chair,
                    secretary=excluded.secretary,
                    participants_json=excluded.participants_json,
                    agenda_json=excluded.agenda_json,
                    audio_path=excluded.audio_path,
                    duration_sec=excluded.duration_sec,
                    status=excluded.status,
                    summary_override=excluded.summary_override,
                    started_at=excluded.started_at,
                    ended_at=excluded.ended_at
                """,
                (
                    meeting.id,
                    meeting.title,
                    meeting.template,
                    meeting.location,
                    meeting.chair,
                    meeting.secretary,
                    json.dumps(meeting.participants, ensure_ascii=False),
                    json.dumps(meeting.agenda, ensure_ascii=False),
                    meeting.audio_path,
                    meeting.duration_sec,
                    meeting.status,
                    meeting.summary_override,
                    meeting.created_at,
                    meeting.started_at,
                    meeting.ended_at,
                ),
            )
            self._conn.commit()

    def save_segment(self, meeting_id: str, segment: Segment, idx: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO segments (id, meeting_id, idx, start, end,
                    speaker, text, kind, confidence)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    idx=excluded.idx, start=excluded.start, end=excluded.end,
                    speaker=excluded.speaker, text=excluded.text,
                    kind=excluded.kind, confidence=excluded.confidence
                """,
                (
                    segment.id,
                    meeting_id,
                    idx,
                    segment.start,
                    segment.end,
                    segment.speaker,
                    segment.text,
                    segment.kind,
                    segment.confidence,
                ),
            )
            self._conn.commit()

    def replace_segments(self, meeting: Meeting) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM segments WHERE meeting_id = ?", (meeting.id,)
            )
            self._conn.commit()
        for segment in meeting.segments:
            # idx theo mốc thời gian để thứ tự luôn đúng kể cả khi câu
            # chuyển lời xong không theo thứ tự phát biểu.
            self.save_segment(meeting.id, segment, int(segment.start * 100))

    def delete_segment(self, segment_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM segments WHERE id = ?", (segment_id,))
            self._conn.commit()

    def load_meeting(self, meeting_id: str) -> Meeting | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if row is None:
                return None
            segment_rows = self._conn.execute(
                "SELECT * FROM segments WHERE meeting_id = ? ORDER BY idx",
                (meeting_id,),
            ).fetchall()
        meeting = Meeting(
            id=row["id"],
            title=row["title"],
            template=row["template"],
            location=row["location"] or "",
            chair=row["chair"] or "",
            secretary=row["secretary"] or "",
            participants=json.loads(row["participants_json"] or "[]"),
            agenda=json.loads(row["agenda_json"] or "[]"),
            audio_path=row["audio_path"] or "",
            duration_sec=row["duration_sec"] or 0.0,
            status=row["status"] or "draft",
            summary_override=row["summary_override"] or "",
            created_at=row["created_at"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
        )
        meeting.segments = [
            Segment(
                id=r["id"],
                start=r["start"],
                end=r["end"],
                speaker=r["speaker"],
                text=r["text"],
                kind=r["kind"] or "speech",
                confidence=r["confidence"],
            )
            for r in segment_rows
        ]
        return meeting

    def list_meetings(self, query: str = "") -> list[dict]:
        """Danh sách tóm tắt cho thanh thư viện, mới nhất trước."""
        query = query.strip()
        with self._lock:
            if query:
                like = f"%{query}%"
                rows = self._conn.execute(
                    """
                    SELECT DISTINCT m.* FROM meetings m
                    LEFT JOIN segments s ON s.meeting_id = m.id
                    WHERE m.title LIKE ? OR s.text LIKE ? OR s.speaker LIKE ?
                    ORDER BY m.created_at DESC
                    """,
                    (like, like, like),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM meetings ORDER BY created_at DESC"
                ).fetchall()
        return [
            {
                "id": r["id"],
                "title": r["title"],
                "status": r["status"],
                "created_at": r["created_at"],
                "duration_sec": r["duration_sec"] or 0.0,
            }
            for r in rows
        ]

    def delete_meeting(self, meeting_id: str, delete_audio: bool = False) -> None:
        meeting = self.load_meeting(meeting_id)
        with self._lock:
            self._conn.execute(
                "DELETE FROM segments WHERE meeting_id = ?", (meeting_id,)
            )
            self._conn.execute(
                "DELETE FROM action_state WHERE meeting_id = ?", (meeting_id,)
            )
            self._conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
            self._conn.commit()
        if delete_audio and meeting and meeting.audio_path:
            try:
                os.unlink(meeting.audio_path)
            except OSError:
                pass

    def mark_interrupted(self) -> list[dict]:
        """Cuộc họp đang ghi dở từ phiên trước (mất điện/đóng app)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM meetings WHERE status = 'recording'"
            ).fetchall()
            self._conn.execute(
                "UPDATE meetings SET status = 'interrupted' "
                "WHERE status = 'recording'"
            )
            self._conn.commit()
        return [{"id": r["id"], "title": r["title"]} for r in rows]

    # -- trạng thái việc cần làm -------------------------------------------
    def set_action_done(self, meeting_id: str, action_key: str, done: bool) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO action_state (meeting_id, action_key, done)
                VALUES (?,?,?)
                ON CONFLICT(meeting_id, action_key)
                DO UPDATE SET done = excluded.done
                """,
                (meeting_id, action_key, 1 if done else 0),
            )
            self._conn.commit()

    def action_done_map(self, meeting_id: str) -> dict[str, bool]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT action_key, done FROM action_state WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchall()
        return {r["action_key"]: bool(r["done"]) for r in rows}
