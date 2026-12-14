import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "meeting_reports.db"

DEFAULT_SETTINGS: Dict[str, str] = {
    "ai_provider": "gemini",
    "gemini_api_key": "",
    "gemini_model": "gemini-3.5-flash",
    "openai_api_key": "",
    "openai_model": "gpt-4o",
    "elevenlabs_api_key": "",
    "soniox_api_key": "",
    "custom_keyterms": "",
    "auto_send_telegram_report": "1",
    "telegram_bot_token": "",
    "telegram_default_chat_id": "",
    "telegram_api_id": "",
    "telegram_api_hash": "",
    "default_ministry": "ក្រសួង/ស្ថាប័ន ................................................",
    "default_department": "អគ្គនាយកដ្ឋាន / នាយកដ្ឋាន ....................................",
    "default_location": "សាលប្រជុំក្រសួង/ស្ថាប័ន",
    "default_preparer_title": "អ្នករៀបចំរបាយការណ៍",
    "default_preparer_name": "",
    "default_approver_title": "ប្រធានអង្គប្រជុំ / ប្រធានអង្គភាព",
    "default_approver_name": "",
    "live_chunk_seconds": "180",
    "upload_chunk_minutes": "10",
    "speech_language": "km-KH",
    "auto_translate_khmer": "1",
    "public_url": "",
    "auth_password_hash": "",
    "auth_secret": "",
}


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "chunks").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "exports").mkdir(parents=True, exist_ok=True)

    with get_conn() as conn:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS meetings (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                meeting_type TEXT NOT NULL DEFAULT 'meeting',
                status TEXT NOT NULL DEFAULT 'processing',
                progress INTEGER NOT NULL DEFAULT 0,
                progress_message TEXT NOT NULL DEFAULT '',
                ministry TEXT NOT NULL DEFAULT '',
                department TEXT NOT NULL DEFAULT '',
                doc_number TEXT NOT NULL DEFAULT '',
                date_str TEXT NOT NULL DEFAULT '',
                time_str TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                chairperson TEXT NOT NULL DEFAULT '',
                participants_summary TEXT NOT NULL DEFAULT '',
                manual_notes TEXT NOT NULL DEFAULT '',
                duration_seconds REAL NOT NULL DEFAULT 0,
                total_chunks INTEGER NOT NULL DEFAULT 0,
                processed_chunks INTEGER NOT NULL DEFAULT 0,
                summary_report TEXT NOT NULL DEFAULT '',
                brief_report TEXT NOT NULL DEFAULT '',
                full_report TEXT NOT NULL DEFAULT '',
                report_json TEXT NOT NULL DEFAULT '{}',
                mindmap_mermaid TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'upload',
                telegram_chat_id TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                file_path TEXT NOT NULL,
                start_sec REAL NOT NULL DEFAULT 0,
                duration_sec REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                transcript_json TEXT NOT NULL DEFAULT '[]',
                chunk_summary TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_meeting ON chunks(meeting_id, chunk_index);

            CREATE TABLE IF NOT EXISTS speakers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT NOT NULL,
                speaker_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'អ្នកចូលរួមប្រជុំ',
                UNIQUE(meeting_id, speaker_key),
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS action_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT NOT NULL,
                task TEXT NOT NULL,
                owner TEXT NOT NULL DEFAULT '',
                deadline TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'មធ្យម',
                status TEXT NOT NULL DEFAULT 'pending',
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS glossary (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                term TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL DEFAULT 'ពាក្យបច្ចេកទេស',
                notes TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS pending_telegram_media (
                pending_id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                file_path TEXT NOT NULL,
                title TEXT NOT NULL,
                meeting_type TEXT NOT NULL DEFAULT 'meeting',
                meeting_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS telegram_authorized_chats (
                chat_id TEXT PRIMARY KEY,
                authorized_by TEXT NOT NULL DEFAULT '',
                authorized_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS telegram_sessions (
                session_id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                meeting_type TEXT NOT NULL DEFAULT 'meeting',
                is_live INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'collecting',
                control_message_id INTEGER NOT NULL DEFAULT 0,
                meeting_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS telegram_session_clips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                clip_index INTEGER NOT NULL,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL DEFAULT '',
                duration_sec REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES telegram_sessions(session_id) ON DELETE CASCADE
            );
            """
        )

        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
            )
        # Safe migration for existing DBs
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(meetings)").fetchall()]
        if "brief_report" not in cols:
            conn.execute("ALTER TABLE meetings ADD COLUMN brief_report TEXT NOT NULL DEFAULT ''")
        if "folder" not in cols:
            conn.execute("ALTER TABLE meetings ADD COLUMN folder TEXT NOT NULL DEFAULT 'ទូទៅ'")
        if "audio_path" not in cols:
            conn.execute("ALTER TABLE meetings ADD COLUMN audio_path TEXT NOT NULL DEFAULT ''")


@contextmanager
def get_conn():
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_all_settings() -> Dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    result = dict(DEFAULT_SETTINGS)
    for r in rows:
        result[r["key"]] = r["value"]
    return result


def get_setting(key: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is not None:
        return row["value"]
    return DEFAULT_SETTINGS.get(key, default)


def update_settings(updates: Dict[str, Any]) -> Dict[str, str]:
    with get_conn() as conn:
        for k, v in updates.items():
            if k in DEFAULT_SETTINGS:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, str(v) if v is not None else ""),
                )
    return get_all_settings()


def create_meeting(
    title: str,
    meeting_type: str = "meeting",
    source: str = "upload",
    ministry: str = "",
    department: str = "",
    doc_number: str = "",
    date_str: str = "",
    time_str: str = "",
    location: str = "",
    chairperson: str = "",
    participants_summary: str = "",
    manual_notes: str = "",
    telegram_chat_id: str = "",
    status: str = "processing",
) -> Dict[str, Any]:
    settings = get_all_settings()
    meeting_id = str(uuid.uuid4())
    ts = now_iso()
    if not ministry:
        ministry = settings.get("default_ministry", "")
    if not department:
        department = settings.get("default_department", "")
    if not location:
        location = settings.get("default_location", "")
    if not date_str:
        date_str = datetime.now().strftime("%d/%m/%Y")
    if not time_str:
        time_str = datetime.now().strftime("%H:%M")

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO meetings (
                id, title, meeting_type, status, progress, progress_message,
                ministry, department, doc_number, date_str, time_str, location,
                chairperson, participants_summary, manual_notes, source,
                telegram_chat_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                meeting_id,
                title,
                meeting_type,
                status,
                "កំពុងរៀបចំ..." if status == "processing" else "កំពុងថតសម្លេងផ្ទាល់...",
                ministry,
                department,
                doc_number,
                date_str,
                time_str,
                location,
                chairperson,
                participants_summary,
                manual_notes,
                source,
                telegram_chat_id,
                ts,
                ts,
            ),
        )
    return get_meeting(meeting_id)


def update_meeting(meeting_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    if not fields:
        return get_meeting(meeting_id)
    allowed = {
        "title", "meeting_type", "status", "progress", "progress_message",
        "ministry", "department", "doc_number", "date_str", "time_str",
        "location", "chairperson", "participants_summary", "manual_notes",
        "duration_seconds", "total_chunks", "processed_chunks",
        "summary_report", "brief_report", "full_report", "report_json", "mindmap_mermaid",
        "error_message", "telegram_chat_id", "folder", "audio_path",
    }
    filtered = {k: v for k, v in fields.items() if k in allowed}
    if not filtered:
        return get_meeting(meeting_id)
    filtered["updated_at"] = now_iso()

    cols = ", ".join(f"{k} = ?" for k in filtered.keys())
    vals = list(filtered.values()) + [meeting_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE meetings SET {cols} WHERE id = ?", vals)
    return get_meeting(meeting_id)


def get_meeting_status(meeting_id: str) -> Optional[Dict[str, Any]]:
    """Ultra-lightweight status fetch (<0.5ms) for smooth progress polling with zero transcript overhead."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, title, meeting_type, status, progress, progress_message,
                   duration_seconds, total_chunks, processed_chunks, error_message, updated_at
            FROM meetings WHERE id = ?
            """,
            (meeting_id,),
        ).fetchone()
    return dict(row) if row else None


def list_processing_meetings() -> List[Dict[str, Any]]:
    """Returns any interrupted 'processing' meetings so the server can auto-resume cleanly on startup."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, audio_path, source FROM meetings WHERE status = 'processing' ORDER BY created_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_meeting(meeting_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if not row:
            return None
        meeting = dict(row)

        chunks = conn.execute(
            "SELECT * FROM chunks WHERE meeting_id = ? ORDER BY chunk_index ASC",
            (meeting_id,),
        ).fetchall()
        speakers = conn.execute(
            "SELECT * FROM speakers WHERE meeting_id = ? ORDER BY id ASC",
            (meeting_id,),
        ).fetchall()
        actions = conn.execute(
            "SELECT * FROM action_items WHERE meeting_id = ? ORDER BY id ASC",
            (meeting_id,),
        ).fetchall()

    speaker_map = {s["speaker_key"]: dict(s) for s in speakers}
    audio_chunks = [c for c in chunks if c["chunk_index"] >= 0]
    live_text_chunks = [c for c in chunks if c["chunk_index"] == -1]

    def _chunks_char_count(ch_list: List[Any]) -> int:
        total = 0
        for ch in ch_list:
            try:
                for sg in json.loads(ch["transcript_json"] or "[]"):
                    if isinstance(sg, dict):
                        total += len(str(sg.get("text", "")))
            except Exception:
                pass
        return total

    audio_chars = _chunks_char_count(audio_chunks)
    live_chars = _chunks_char_count(live_text_chunks)
    active_chunks = audio_chunks if (audio_chars > 0 and audio_chars >= live_chars * 0.7) else (live_text_chunks or audio_chunks)

    transcript: List[Dict[str, Any]] = []
    for c in active_chunks:
        try:
            segs = json.loads(c["transcript_json"] or "[]")
        except json.JSONDecodeError:
            segs = []
        for local_idx, seg in enumerate(segs):
            s_key = seg.get("speaker", "Speaker 1")
            sp = speaker_map.get(s_key)
            transcript.append(
                {
                    "chunk_id": c["id"],
                    "chunk_index": c["chunk_index"],
                    "seg_idx": local_idx,
                    "start": seg.get("start", ""),
                    "end": seg.get("end", ""),
                    "speaker_key": s_key,
                    "speaker_name": sp["display_name"] if sp else s_key,
                    "speaker_role": sp["role"] if sp else seg.get("role", "អ្នកចូលរួមប្រជុំ"),
                    "text": seg.get("text", ""),
                    "original_text": seg.get("original_text", ""),
                    "language": seg.get("language", "km"),
                }
            )

    try:
        meeting["report_data"] = json.loads(meeting.get("report_json") or "{}")
    except json.JSONDecodeError:
        meeting["report_data"] = {}

    meeting["transcript"] = transcript
    meeting["speakers"] = [dict(s) for s in speakers]
    meeting["action_items"] = [dict(a) for a in actions]
    meeting["chunks_count"] = len(chunks)
    return meeting


def update_transcript_segment(
    meeting_id: str,
    chunk_id: int,
    seg_idx: int,
    new_text: str,
    new_speaker: Optional[str] = None,
) -> bool:
    """Updates one exact transcript sentence inline so user fixes misheard names/numbers before report export."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, transcript_json FROM chunks WHERE id = ? AND meeting_id = ?",
            (chunk_id, meeting_id),
        ).fetchone()
        if not row:
            return False
        try:
            segs = json.loads(row["transcript_json"] or "[]")
        except json.JSONDecodeError:
            return False
        if not isinstance(segs, list) or seg_idx < 0 or seg_idx >= len(segs):
            return False
        if not isinstance(segs[seg_idx], dict):
            return False
        segs[seg_idx]["text"] = new_text.strip()
        if new_speaker is not None and new_speaker.strip():
            segs[seg_idx]["speaker"] = new_speaker.strip()
        conn.execute(
            "UPDATE chunks SET transcript_json = ? WHERE id = ?",
            (json.dumps(segs, ensure_ascii=False), chunk_id),
        )
        conn.execute(
            "UPDATE meetings SET updated_at = ? WHERE id = ?",
            (now_iso(), meeting_id),
        )
        return True


def list_meetings(limit: int = 100) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, title, meeting_type, status, progress, progress_message,
                   ministry, department, date_str, time_str, location, chairperson,
                   duration_seconds, total_chunks, processed_chunks, source,
                   folder, audio_path, created_at, updated_at
            FROM meetings
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_meeting(meeting_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
    return cur.rowcount > 0


def add_chunk(
    meeting_id: str,
    chunk_index: int,
    file_path: str,
    start_sec: float = 0.0,
    duration_sec: float = 0.0,
    status: str = "pending",
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO chunks (
                meeting_id, chunk_index, file_path, start_sec, duration_sec, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (meeting_id, chunk_index, file_path, start_sec, duration_sec, status, now_iso()),
        )
        return int(cur.lastrowid)


def update_chunk(
    chunk_id: int,
    status: Optional[str] = None,
    transcript_segments: Optional[List[Dict[str, Any]]] = None,
    chunk_summary: Optional[str] = None,
    duration_sec: Optional[float] = None,
    error_message: Optional[str] = None,
) -> None:
    updates: Dict[str, Any] = {}
    if status is not None:
        updates["status"] = status
    if transcript_segments is not None:
        updates["transcript_json"] = json.dumps(transcript_segments, ensure_ascii=False)
    if chunk_summary is not None:
        updates["chunk_summary"] = chunk_summary
    if duration_sec is not None:
        updates["duration_sec"] = duration_sec
    if error_message is not None:
        updates["error_message"] = error_message
    if not updates:
        return
    cols = ", ".join(f"{k} = ?" for k in updates.keys())
    vals = list(updates.values()) + [chunk_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE chunks SET {cols} WHERE id = ?", vals)


def clear_meeting_chunks(meeting_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM chunks WHERE meeting_id = ?", (meeting_id,))


def get_meeting_chunks(meeting_id: str) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM chunks WHERE meeting_id = ? ORDER BY chunk_index ASC",
            (meeting_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def append_live_text_segment(
    meeting_id: str,
    start_str: str,
    end_str: str,
    speaker_key: str,
    role: str,
    text: str,
    language: str = "km",
    original_text: str = "",
) -> None:
    """Persists real-time browser speech recognition segments into chunk_index = -1."""
    clean_text = (text or "").strip()
    if not clean_text:
        return
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, transcript_json FROM chunks WHERE meeting_id = ? AND chunk_index = -1",
            (meeting_id,),
        ).fetchone()
        seg = {
            "start": start_str,
            "end": end_str,
            "speaker": speaker_key or "Speaker 1",
            "role": role or "អ្នកដឹកនាំប្រជុំ / ប្រធានអង្គប្រជុំ",
            "language": language,
            "text": clean_text,
            "original_text": (original_text or "").strip(),
        }
        if row:
            try:
                segs = json.loads(row["transcript_json"] or "[]")
            except json.JSONDecodeError:
                segs = []
            segs.append(seg)
            conn.execute(
                "UPDATE chunks SET transcript_json = ?, status = 'done' WHERE id = ?",
                (json.dumps(segs, ensure_ascii=False), row["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO chunks (
                    meeting_id, chunk_index, file_path, start_sec, duration_sec,
                    status, transcript_json, chunk_summary, created_at
                ) VALUES (?, -1, 'live_speech', 0, 0, 'done', ?, '', ?)
                """,
                (meeting_id, json.dumps([seg], ensure_ascii=False), now_iso()),
            )
    upsert_speakers(
        meeting_id,
        [{"speaker_key": speaker_key or "Speaker 1", "display_name": speaker_key or "អ្នកនិយាយទី១", "role": role or "អ្នកដឹកនាំប្រជុំ / ប្រធានអង្គប្រជុំ"}],
    )


def upsert_speakers(meeting_id: str, speakers: List[Dict[str, str]]) -> None:
    if not isinstance(speakers, list):
        return
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone():
            return
        for sp in speakers:
            if not isinstance(sp, dict):
                continue
            key = str(sp.get("speaker_key", "")).strip()
            if not key:
                continue
            name = str(sp.get("display_name", key)).strip() or key
            role = str(sp.get("role", "អ្នកចូលរួមប្រជុំ")).strip() or "អ្នកចូលរួមប្រជុំ"
            conn.execute(
                """
                INSERT INTO speakers (meeting_id, speaker_key, display_name, role)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(meeting_id, speaker_key) DO UPDATE SET
                    display_name = CASE
                        WHEN speakers.display_name = speakers.speaker_key THEN excluded.display_name
                        ELSE speakers.display_name
                    END,
                    role = CASE
                        WHEN speakers.role = 'អ្នកចូលរួមប្រជុំ' AND excluded.role != '' THEN excluded.role
                        ELSE speakers.role
                    END
                """,
                (meeting_id, key, name, role),
            )


def update_speaker_by_id(speaker_id: int, display_name: str, role: str) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute("SELECT meeting_id FROM speakers WHERE id = ?", (speaker_id,)).fetchone()
        conn.execute(
            "UPDATE speakers SET display_name = ?, role = ? WHERE id = ?",
            (display_name, role, speaker_id),
        )
    return row["meeting_id"] if row else None


def add_manual_speaker(meeting_id: str, display_name: str, role: str) -> Dict[str, Any]:
    with get_conn() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM speakers WHERE meeting_id = ?", (meeting_id,)).fetchone()["c"]
        key = f"Speaker {cnt + 1}"
        cur = conn.execute(
            "INSERT INTO speakers (meeting_id, speaker_key, display_name, role) VALUES (?, ?, ?, ?)",
            (meeting_id, key, display_name.strip(), role.strip()),
        )
        row = conn.execute("SELECT * FROM speakers WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def save_pending_tg_media(
    chat_id: str,
    file_path: str,
    title: str,
    meeting_type: str = "meeting",
) -> str:
    pid = uuid.uuid4().hex[:10]
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO pending_telegram_media (pending_id, chat_id, file_path, title, meeting_type, meeting_id, created_at)
            VALUES (?, ?, ?, ?, ?, '', ?)
            """,
            (pid, str(chat_id), str(file_path), title, meeting_type, now_iso()),
        )
    return pid


def get_pending_tg_media(pending_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM pending_telegram_media WHERE pending_id = ?", (pending_id,)
        ).fetchone()
    return dict(row) if row else None


def update_pending_tg_media(pending_id: str, **fields: Any) -> None:
    allowed = {"meeting_type", "meeting_id", "title"}
    filtered = {k: v for k, v in fields.items() if k in allowed}
    if not filtered:
        return
    cols = ", ".join(f"{k} = ?" for k in filtered.keys())
    vals = list(filtered.values()) + [pending_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE pending_telegram_media SET {cols} WHERE pending_id = ?", vals)


def is_telegram_chat_authorized(chat_id: Any) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT chat_id FROM telegram_authorized_chats WHERE chat_id = ?",
            (str(chat_id),),
        ).fetchone()
    return row is not None


def authorize_telegram_chat(chat_id: Any, user_label: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO telegram_authorized_chats (chat_id, authorized_by, authorized_at)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET authorized_by = excluded.authorized_by, authorized_at = excluded.authorized_at
            """,
            (str(chat_id), user_label, now_iso()),
        )


def revoke_telegram_chat(chat_id: Any) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM telegram_authorized_chats WHERE chat_id = ?", (str(chat_id),))


def revoke_all_telegram_chats() -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM telegram_authorized_chats")


def get_or_create_tg_session(chat_id: Any, meeting_type: str = "meeting", is_live: bool = False) -> Dict[str, Any]:
    cid = str(chat_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM telegram_sessions WHERE chat_id = ? AND status = 'collecting' ORDER BY created_at DESC LIMIT 1",
            (cid,),
        ).fetchone()
        if row:
            sess = dict(row)
        else:
            sid = uuid.uuid4().hex[:10]
            ts = now_iso()
            conn.execute(
                """
                INSERT INTO telegram_sessions (session_id, chat_id, title, meeting_type, is_live, status, control_message_id, meeting_id, created_at, updated_at)
                VALUES (?, ?, '', ?, ?, 'collecting', 0, '', ?, ?)
                """,
                (sid, cid, meeting_type, 1 if is_live else 0, ts, ts),
            )
            sess = dict(conn.execute("SELECT * FROM telegram_sessions WHERE session_id = ?", (sid,)).fetchone())
        clips = conn.execute(
            "SELECT * FROM telegram_session_clips WHERE session_id = ? ORDER BY clip_index ASC, id ASC",
            (sess["session_id"],),
        ).fetchall()
    sess["clips"] = [dict(c) for c in clips]
    return sess


def get_tg_session(session_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM telegram_sessions WHERE session_id = ?", (session_id,)).fetchone()
        if not row:
            return None
        sess = dict(row)
        clips = conn.execute(
            "SELECT * FROM telegram_session_clips WHERE session_id = ? ORDER BY clip_index ASC, id ASC",
            (session_id,),
        ).fetchall()
    sess["clips"] = [dict(c) for c in clips]
    return sess


def update_tg_session(session_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {"title", "meeting_type", "is_live", "status", "control_message_id", "meeting_id"}
    filtered = {k: v for k, v in fields.items() if k in allowed}
    if not filtered:
        return get_tg_session(session_id)
    filtered["updated_at"] = now_iso()
    cols = ", ".join(f"{k} = ?" for k in filtered.keys())
    vals = list(filtered.values()) + [session_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE telegram_sessions SET {cols} WHERE session_id = ?", vals)
    return get_tg_session(session_id)


def add_tg_session_clip(session_id: str, file_path: str, file_name: str, duration_sec: float = 0.0) -> Dict[str, Any]:
    with get_conn() as conn:
        cnt = conn.execute(
            "SELECT COUNT(*) AS c FROM telegram_session_clips WHERE session_id = ?", (session_id,)
        ).fetchone()["c"]
        conn.execute(
            """
            INSERT INTO telegram_session_clips (session_id, clip_index, file_path, file_name, duration_sec, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (session_id, cnt + 1, str(file_path), file_name, float(duration_sec or 0.0), now_iso()),
        )
        conn.execute("UPDATE telegram_sessions SET updated_at = ? WHERE session_id = ?", (now_iso(), session_id))
    return get_tg_session(session_id)


def clear_tg_session(chat_id: Any) -> None:
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM telegram_sessions WHERE chat_id = ? AND status = 'collecting'",
            (str(chat_id),),
        )


def replace_action_items(meeting_id: str, items: List[Dict[str, Any]]) -> None:
    if not isinstance(items, list):
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM action_items WHERE meeting_id = ?", (meeting_id,))
        for item in items:
            if not isinstance(item, dict):
                continue
            task = str(item.get("task", "")).strip()
            if not task:
                continue
            conn.execute(
                """
                INSERT INTO action_items (meeting_id, task, owner, deadline, priority, status)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    meeting_id,
                    task,
                    str(item.get("owner", "")),
                    str(item.get("deadline", "")),
                    str(item.get("priority", "មធ្យម")),
                    str(item.get("status", "pending")),
                ),
            )


def toggle_action_item(item_id: int, status: str) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE action_items SET status = ? WHERE id = ?", (status, item_id))


def list_glossary() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM glossary ORDER BY category, term").fetchall()
    return [dict(r) for r in rows]


def add_glossary_term(term: str, category: str = "ពាក្យបច្ចេកទេស", notes: str = "") -> Dict[str, Any]:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO glossary (term, category, notes)
            VALUES (?, ?, ?)
            ON CONFLICT(term) DO UPDATE SET category = excluded.category, notes = excluded.notes
            """,
            (term.strip(), category.strip(), notes.strip()),
        )
        row = conn.execute("SELECT * FROM glossary WHERE term = ?", (term.strip(),)).fetchone()
    return dict(row)


def delete_glossary_term(term_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM glossary WHERE id = ?", (term_id,))
    return cur.rowcount > 0


def add_chat_message(meeting_id: Optional[str], role: str, content: str) -> Dict[str, Any]:
    ts = now_iso()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO chat_messages (meeting_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (meeting_id, role, content, ts),
        )
        return {
            "id": int(cur.lastrowid),
            "meeting_id": meeting_id,
            "role": role,
            "content": content,
            "created_at": ts,
        }


def get_chat_messages(meeting_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        if meeting_id:
            rows = conn.execute(
                "SELECT * FROM chat_messages WHERE meeting_id = ? ORDER BY id ASC LIMIT ?",
                (meeting_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM chat_messages WHERE meeting_id IS NULL ORDER BY id ASC LIMIT ?",
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]
