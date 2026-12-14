import asyncio
import concurrent.futures
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiofiles
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import ai_engine, audio_processor, config, database, exporter, security, telegram_bot, tunnel

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("meeting_app")

BASE_DIR = Path(__file__).resolve().parent.parent
_ACTIVE_MEETING_JOBS: set = set()
_ACTIVE_JOBS_LOCK = threading.Lock()
_LIVE_WORKERS: Dict[str, threading.Thread] = {}
_LIVE_WORKERS_LOCK = threading.Lock()


def _schedule_bg_thread(fn, *args) -> None:
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()


def _schedule_telegram_audio_backup(audio_path: str, title: str, duration_seconds: float = 0.0) -> None:
    """Permanently backs up original recorded/uploaded audio to owner's Telegram Cloud in background."""
    def _run():
        try:
            res = asyncio.run(
                telegram_bot.backup_audio_to_telegram(
                    audio_path=audio_path,
                    title=title,
                    duration_seconds=duration_seconds,
                )
            )
            if res.get("ok"):
                logger.info("Permanent Telegram Cloud audio backup OK (%s, %.2f MB)", res.get("method"), float(res.get("size_mb") or 0))
        except Exception as exc:
            logger.warning("Telegram Cloud audio backup skipped: %s", exc)
    _schedule_bg_thread(_run)


def _run_live_chunk_worker(meeting_id: str) -> None:
    """Sequentially transcribes pending live chunks in the background so uploads return <0.3s and NEVER drop audio!"""
    try:
        while True:
            meeting = database.get_meeting(meeting_id)
            if not meeting:
                break
            chunks = database.get_meeting_chunks(meeting_id)
            pending = [
                ch for ch in chunks
                if ch["chunk_index"] >= 0 and ch["status"] == "pending" and Path(ch["file_path"]).is_file()
            ]
            if not pending:
                break
            ch = pending[0]
            cid = ch["id"]
            cidx = ch["chunk_index"]
            fpath = ch["file_path"]
            start_sec = float(ch.get("start_sec") or 0.0)
            actual_dur = float(ch.get("duration_sec") or 0.0)
            database.update_chunk(cid, status="processing")
            try:
                prev_transcript = meeting.get("transcript") or []
                prev_context = " ".join(
                    str(s.get("text", "")).strip() for s in prev_transcript[-3:] if isinstance(s, dict) and s.get("text")
                )[-220:]
                result: Dict[str, Any] = {"segments": [], "speakers": [], "chunk_summary": ""}
                silent = audio_processor.is_audio_silent(fpath)
                if not silent:
                    result = ai_engine.transcribe_audio_chunk(
                        fpath,
                        meeting["meeting_type"],
                        start_sec,
                        actual_dur,
                        prev_context,
                        True,
                    )
                database.update_chunk(
                    cid,
                    status="done",
                    transcript_segments=result["segments"],
                    chunk_summary=result["chunk_summary"],
                    duration_sec=actual_dur,
                )
                if result["speakers"]:
                    database.upsert_speakers(meeting_id, result["speakers"])
                done_cnt = sum(1 for x in database.get_meeting_chunks(meeting_id) if x["chunk_index"] >= 0 and x["status"] == "done")
                database.update_meeting(
                    meeting_id,
                    processed_chunks=done_cnt,
                    progress_message=f"បានបំលែងសម្លេងផ្ទាល់រួច {done_cnt} ផ្នែក",
                )
            except Exception as exc:
                logger.warning("Live chunk %s/%d failed: %s", meeting_id, cidx, exc)
                database.update_chunk(cid, status="error", error_message=str(exc))
    finally:
        with _LIVE_WORKERS_LOCK:
            if _LIVE_WORKERS.get(meeting_id) is threading.current_thread():
                _LIVE_WORKERS.pop(meeting_id, None)


def _enqueue_live_chunk_worker(meeting_id: str) -> None:
    with _LIVE_WORKERS_LOCK:
        existing = _LIVE_WORKERS.get(meeting_id)
        if existing and existing.is_alive():
            return
        t = threading.Thread(target=_run_live_chunk_worker, args=(meeting_id,), daemon=True)
        _LIVE_WORKERS[meeting_id] = t
        t.start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    security.ensure_security_initialized()
    config.sync_env_to_db()
    # Detect permanent Cloud HTTPS URL (e.g. Hugging Face Spaces SPACE_HOST) or start local Cloudflare Quick Tunnel
    cloud_url = config.get_cloud_public_url()
    if cloud_url:
        tunnel.tunnel_manager.public_url = cloud_url
        tunnel.tunnel_manager.running = True
        database.update_settings({"public_url": cloud_url})
        logger.info("Cloud Permanent HTTPS URL active: %s", cloud_url)
    elif tunnel.find_cloudflared():
        await asyncio.to_thread(tunnel.tunnel_manager.start, 8000)
    # Auto-start Telegram bot if token is configured
    settings = config.get_effective_settings()
    if settings.get("telegram_bot_token"):
        await telegram_bot.bot_manager.start()
        pub_now = cloud_url or tunnel.tunnel_manager.public_url or settings.get("public_url", "")
        if pub_now and str(pub_now).startswith("https://"):
            await telegram_bot.bot_manager.sync_public_url(str(pub_now), notify_chat=True)
    # Start self-healing tunnel watchdog only on local PC (not needed when running natively on Cloud HTTPS)
    if not cloud_url and tunnel.find_cloudflared():
        main_loop = asyncio.get_running_loop()

        def _on_tunnel_url_changed(new_url: str) -> None:
            try:
                main_loop.call_soon_threadsafe(
                    main_loop.create_task,
                    telegram_bot.bot_manager.sync_public_url(new_url, notify_chat=True),
                )
            except Exception:
                pass

        tunnel.tunnel_manager.start_watchdog(8000, on_url_change=_on_tunnel_url_changed)
    # Auto-resume any interrupted 'processing' meetings left from before a server restart
    for pending in database.list_processing_meetings():
        mid = pending["id"]
        apath = pending.get("audio_path") or ""
        if apath and Path(apath).is_file():
            logger.info("Auto-resuming interrupted upload meeting %s", mid)
            _schedule_bg_thread(_process_uploaded_audio_bg, mid, apath)
        else:
            logger.info("Auto-resuming interrupted finalize meeting %s", mid)
            _schedule_bg_thread(_finalize_meeting_bg, mid)
    yield
    await telegram_bot.bot_manager.stop()
    tunnel.tunnel_manager.stop()


app = FastAPI(
    title="Khmer Smart Meeting AI & Telegram Bot",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

PUBLIC_API_PATHS = {
    "/api/ping",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
}


@app.middleware("http")
async def auth_guard_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        token = request.cookies.get(security.COOKIE_NAME)
        if not security.verify_session_token(token):
            return JSONResponse(
                status_code=401,
                content={"detail": "🔒 សូមបញ្ចូលពាក្យសម្ងាត់ជាមុនសិនដើម្បីចូលប្រើប្រាស់កម្មវិធី!"},
            )
    resp = await call_next(request)
    if path.startswith("/static/"):
        resp.headers.setdefault("Cache-Control", "public, max-age=604800")
    return resp


# ---------- Pydantic Models ----------

class LoginRequest(BaseModel):
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str

class SettingsUpdate(BaseModel):
    ai_provider: Optional[str] = None
    gemini_api_key: Optional[str] = None
    gemini_model: Optional[str] = None
    openai_api_key: Optional[str] = None
    openai_model: Optional[str] = None
    elevenlabs_api_key: Optional[str] = None
    soniox_api_key: Optional[str] = None
    custom_keyterms: Optional[str] = None
    auto_send_telegram_report: Optional[str] = None
    telegram_bot_token: Optional[str] = None
    telegram_default_chat_id: Optional[str] = None
    telegram_api_id: Optional[str] = None
    telegram_api_hash: Optional[str] = None
    default_ministry: Optional[str] = None
    default_department: Optional[str] = None
    default_location: Optional[str] = None
    default_preparer_title: Optional[str] = None
    default_preparer_name: Optional[str] = None
    default_approver_title: Optional[str] = None
    default_approver_name: Optional[str] = None
    live_chunk_seconds: Optional[str] = None
    upload_chunk_minutes: Optional[str] = None
    speech_language: Optional[str] = None
    auto_translate_khmer: Optional[str] = None


class TranslateRequest(BaseModel):
    text: str


class LiveTextRequest(BaseModel):
    start: str = "00:00:00"
    end: str = "00:00:00"
    speaker_key: str = "Speaker 1"
    role: str = "អ្នកដឹកនាំប្រជុំ / ប្រធានអង្គប្រជុំ"
    text: str
    language: str = "km"
    auto_translate: bool = True
    duration_seconds: Optional[float] = None


class TranscriptSegmentUpdate(BaseModel):
    chunk_id: int
    seg_idx: int
    text: str
    speaker: Optional[str] = None


class TelegramTestRequest(BaseModel):
    chat_id: Optional[str] = None


class LiveStartRequest(BaseModel):
    title: str
    meeting_type: str = "meeting"
    ministry: str = ""
    department: str = ""
    doc_number: str = ""
    date_str: str = ""
    time_str: str = ""
    location: str = ""
    chairperson: str = ""
    participants_summary: str = ""
    manual_notes: str = ""


class MeetingUpdateRequest(BaseModel):
    title: Optional[str] = None
    meeting_type: Optional[str] = None
    folder: Optional[str] = None
    ministry: Optional[str] = None
    department: Optional[str] = None
    doc_number: Optional[str] = None
    date_str: Optional[str] = None
    time_str: Optional[str] = None
    location: Optional[str] = None
    chairperson: Optional[str] = None
    participants_summary: Optional[str] = None
    manual_notes: Optional[str] = None
    summary_report: Optional[str] = None
    full_report: Optional[str] = None


class ReportContentUpdateRequest(BaseModel):
    brief_bullets: Optional[list] = None
    executive_summary: Optional[str] = None
    decisions: Optional[list] = None
    recommendations: Optional[list] = None
    closing_remarks: Optional[str] = None


class SpeakerUpdateRequest(BaseModel):
    display_name: str
    role: str


class ActionToggleRequest(BaseModel):
    status: str


class GlossaryAddRequest(BaseModel):
    term: str
    category: str = "ពាក្យបច្ចេកទេស"
    notes: str = ""


class ChatRequest(BaseModel):
    question: str
    meeting_id: Optional[str] = None


class SendTelegramRequest(BaseModel):
    chat_id: Optional[str] = None
    mode: str = "full"
    include_transcript: bool = False


class DemoRequest(BaseModel):
    meeting_type: str = "meeting"


class AudioEditRequest(BaseModel):
    action: str  # trim | cut_region | remove_silence | enhance | restore_original | split
    start_sec: float = 0.0
    end_sec: float = 0.0
    split_sec: float = 0.0
    gain_db: float = 0.0
    denoise: bool = True
    far_field: bool = True
    noise_db: int = -38
    min_silence: float = 2.5
    new_title: Optional[str] = None


# ---------- Frontend Entry ----------

@app.get("/", response_class=HTMLResponse)
async def serve_index():
    html_file = BASE_DIR / "templates" / "index.html"
    return HTMLResponse(html_file.read_text(encoding="utf-8"))


@app.get("/favicon.ico")
async def serve_favicon():
    return FileResponse(str(BASE_DIR / "static" / "icons" / "logo.svg"), media_type="image/svg+xml")


# ---------- Auth & Health & Settings ----------

@app.get("/api/ping")
async def api_ping():
    return {"ok": True}


@app.get("/api/auth/status")
async def api_auth_status(request: Request):
    token = request.cookies.get(security.COOKIE_NAME)
    return {"authenticated": security.verify_session_token(token)}


@app.post("/api/auth/login")
async def api_auth_login(payload: LoginRequest, request: Request, response: Response):
    if not security.check_app_password(payload.password):
        raise HTTPException(status_code=401, detail="❌ ពាក្យសម្ងាត់មិនត្រឹមត្រូវទេ! សូមព្យាយាមម្តងទៀត។")
    token = security.create_session_token()
    is_https = (request.url.scheme == "https") or (request.headers.get("x-forwarded-proto", "").lower() == "https")
    response.set_cookie(
        key=security.COOKIE_NAME,
        value=token,
        max_age=security.SESSION_TTL_SECONDS,
        httponly=True,
        samesite="none" if is_https else "lax",
        secure=is_https,
        path="/",
    )
    return {"authenticated": True}


@app.post("/api/auth/logout")
async def api_auth_logout(response: Response):
    response.delete_cookie(key=security.COOKIE_NAME, path="/")
    return {"authenticated": False}


@app.post("/api/auth/change-password")
async def api_auth_change_password(payload: ChangePasswordRequest, request: Request, response: Response):
    if not security.check_app_password(payload.current_password):
        raise HTTPException(status_code=400, detail="❌ ពាក្យសម្ងាត់ចាស់មិនត្រឹមត្រូវទេ!")
    if len(payload.new_password.strip()) < 6:
        raise HTTPException(status_code=400, detail="⚠️ ពាក្យសម្ងាត់ថ្មីត្រូវមានយ៉ាងតិច ៦ តួអក្សរ!")
    security.change_app_password(payload.new_password.strip())
    database.revoke_all_telegram_chats()
    new_token = security.create_session_token()
    is_https = (request.url.scheme == "https") or (request.headers.get("x-forwarded-proto", "").lower() == "https")
    response.set_cookie(
        key=security.COOKIE_NAME,
        value=new_token,
        max_age=security.SESSION_TTL_SECONDS,
        httponly=True,
        samesite="none" if is_https else "lax",
        secure=is_https,
        path="/",
    )
    return {"ok": True}


@app.get("/api/health")
async def api_health():
    ffmpeg, ffprobe = audio_processor.get_ffmpeg_paths()
    settings = config.get_effective_settings()
    provider = settings.get("ai_provider", "gemini")
    has_key = bool(
        settings.get("gemini_api_key") if provider == "gemini" else settings.get("openai_api_key")
    )
    return {
        "status": "ok",
        "ffmpeg_available": bool(ffmpeg),
        "ffprobe_available": bool(ffprobe),
        "ai_provider": provider,
        "ai_key_configured": has_key,
        "free_mode_ready": True,
        "asr": ai_engine.get_active_asr_info(settings),
        "telegram": telegram_bot.bot_manager.status(),
        "tunnel": tunnel.tunnel_manager.status(8000),
        "meeting_types": config.MEETING_TYPES,
        "speaker_roles": config.SPEAKER_ROLES,
    }


@app.get("/api/settings")
async def api_get_settings():
    s = dict(config.get_effective_settings())
    s.pop("auth_password_hash", None)
    s.pop("auth_secret", None)
    return {"settings": s, "telegram": telegram_bot.bot_manager.status()}


@app.post("/api/settings")
async def api_update_settings(payload: SettingsUpdate):
    old_token = database.get_setting("telegram_bot_token")
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    updated = dict(database.update_settings(updates))
    updated.pop("auth_password_hash", None)
    updated.pop("auth_secret", None)

    new_token = updated.get("telegram_bot_token", "").strip()
    if new_token != old_token or (new_token and not telegram_bot.bot_manager.running):
        if new_token:
            await telegram_bot.bot_manager.start()
        else:
            await telegram_bot.bot_manager.stop()

    return {"settings": updated, "telegram": telegram_bot.bot_manager.status()}


@app.post("/api/telegram/restart")
async def api_telegram_restart():
    st = await telegram_bot.bot_manager.start()
    return {"telegram": st}


@app.get("/api/telegram/chats")
async def api_telegram_chats():
    chats = await telegram_bot.detect_recent_chats()
    return {"chats": chats}


@app.post("/api/telegram/test")
async def api_telegram_test(payload: TelegramTestRequest):
    try:
        res = await telegram_bot.send_test_message(payload.chat_id)
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/tunnel/status")
async def api_tunnel_status():
    return {"tunnel": tunnel.tunnel_manager.status(8000)}


@app.post("/api/tunnel/start")
async def api_tunnel_start():
    st = await asyncio.to_thread(tunnel.tunnel_manager.start, 8000)
    return {"tunnel": st}


@app.post("/api/tunnel/stop")
async def api_tunnel_stop():
    tunnel.tunnel_manager.stop()
    return {"tunnel": tunnel.tunnel_manager.status(8000)}


@app.post("/api/translate")
async def api_translate(payload: TranslateRequest):
    res = await asyncio.to_thread(ai_engine.translate_to_formal_khmer, payload.text)
    return res


# ---------- Meetings CRUD & Demo ----------

@app.get("/api/meetings")
async def api_list_meetings():
    return {"meetings": database.list_meetings(limit=200)}


@app.get("/api/meetings/{meeting_id}/status")
async def api_get_meeting_status(meeting_id: str):
    """Lightweight status endpoint (~250 bytes) for butter-smooth progress polling without reloading transcripts/iframes."""
    st = database.get_meeting_status(meeting_id)
    if not st:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    return {"status": st}


@app.get("/api/meetings/{meeting_id}")
async def api_get_meeting(meeting_id: str):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    return {"meeting": m}


@app.patch("/api/meetings/{meeting_id}")
async def api_update_meeting(meeting_id: str, payload: MeetingUpdateRequest):
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    m = database.update_meeting(meeting_id, **updates)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    return {"meeting": m}


@app.delete("/api/meetings/{meeting_id}")
async def api_delete_meeting(meeting_id: str):
    ok = database.delete_meeting(meeting_id)
    if not ok:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    return {"deleted": True}


@app.post("/api/meetings/demo")
async def api_create_demo(payload: DemoRequest):
    m = ai_engine.create_demo_meeting(payload.meeting_type)
    return {"meeting": m}


# ---------- Live 25-Hour Recording Pipeline ----------

@app.post("/api/meetings/live/start")
async def api_live_start(payload: LiveStartRequest):
    m = database.create_meeting(
        title=payload.title.strip() or f"កិច្ចប្រជុំផ្ទាល់ ({database.now_iso()})",
        meeting_type=payload.meeting_type,
        source="live",
        ministry=payload.ministry,
        department=payload.department,
        doc_number=payload.doc_number,
        date_str=payload.date_str,
        time_str=payload.time_str,
        location=payload.location,
        chairperson=payload.chairperson,
        participants_summary=payload.participants_summary,
        manual_notes=payload.manual_notes,
        status="recording",
    )
    return {"meeting": m}


@app.post("/api/meetings/{meeting_id}/live/chunk")
async def api_live_chunk(
    meeting_id: str,
    chunk_index: int = Form(...),
    start_sec: float = Form(0.0),
    duration_sec: float = Form(0.0),
    has_browser_text: str = Form("0"),
    file: UploadFile = File(...),
):
    """
    INSTANT ZERO-LAG LIVE AUDIO CAPTURE:
    - Streams raw recorded audio straight to disk (<0.05s, ZERO FFmpeg CPU lag during recording!)
      so long multi-hour meetings NEVER lag, NEVER time out, and NEVER lose minutes!
    - Only runs background chunk transcription during capture when browser live captions are absent
      or a fast Pro STT API (Soniox / ElevenLabs) is configured.
    """
    meeting = database.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")

    chunk_dir = database.DATA_DIR / "chunks" / meeting_id
    chunk_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename or "live.webm").suffix or ".webm"
    raw_path = chunk_dir / f"live_{chunk_index:04d}{ext}"

    async with aiofiles.open(raw_path, "wb") as out:
        while True:
            data = await file.read(4 * 1024 * 1024)
            if not data:
                break
            await out.write(data)

    actual_dur = float(duration_sec or 0.0)
    if actual_dur <= 0:
        actual_dur = await asyncio.to_thread(audio_processor.get_audio_duration, str(raw_path))

    database.add_chunk(
        meeting_id,
        chunk_index,
        str(raw_path),
        start_sec=start_sec,
        duration_sec=actual_dur,
        status="pending",
    )

    new_total_dur = max(float(meeting.get("duration_seconds", 0)), start_sec + actual_dur)
    database.update_meeting(
        meeting_id,
        duration_seconds=new_total_dur,
        total_chunks=max(int(meeting.get("total_chunks") or 0), chunk_index + 1),
        progress_message=f"បានរក្សាទុកសម្លេងផ្នែកទី {chunk_index + 1} ដោយសុវត្ថិភាព...",
    )

    settings = config.get_effective_settings()
    has_pro_stt = bool((settings.get("soniox_api_key") or "").strip() or (settings.get("elevenlabs_api_key") or "").strip())
    if has_pro_stt or has_browser_text != "1":
        _enqueue_live_chunk_worker(meeting_id)

    return {
        "ok": True,
        "chunk_index": chunk_index,
        "saved_duration": actual_dur,
        "total_duration": new_total_dur,
        "segments": [],
        "chunk_summary": "",
        "error": None,
    }


@app.get("/api/meetings/{meeting_id}/live/poll")
async def api_live_poll(meeting_id: str):
    meeting = database.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    return {
        "transcript": meeting.get("transcript") or [],
        "processed_chunks": meeting.get("processed_chunks") or 0,
        "total_chunks": meeting.get("total_chunks") or 0,
        "duration_seconds": meeting.get("duration_seconds") or 0,
        "progress_message": meeting.get("progress_message") or "",
    }


@app.post("/api/meetings/{meeting_id}/live/text")
async def api_live_text(meeting_id: str, payload: LiveTextRequest):
    meeting = database.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")

    raw_text = (payload.text or "").strip()
    khmer_text = raw_text
    translated = False
    if payload.auto_translate and ai_engine.contains_latin(raw_text):
        tr = await asyncio.to_thread(ai_engine.translate_to_formal_khmer, raw_text)
        khmer_text = tr.get("khmer_text") or raw_text
        translated = tr.get("translated") == "true"

    database.append_live_text_segment(
        meeting_id=meeting_id,
        start_str=payload.start,
        end_str=payload.end,
        speaker_key=payload.speaker_key,
        role=payload.role,
        text=khmer_text,
        language=payload.language,
        original_text=raw_text if translated else "",
    )
    if payload.duration_seconds is not None:
        database.update_meeting(
            meeting_id,
            duration_seconds=max(float(meeting.get("duration_seconds", 0)), float(payload.duration_seconds)),
        )
    return {"ok": True, "khmer_text": khmer_text, "original_text": raw_text, "translated": translated}


@app.patch("/api/meetings/{meeting_id}/transcript")
async def api_update_transcript_segment(meeting_id: str, payload: TranscriptSegmentUpdate):
    """Inline Transcript Editor (Upgrade A3): fix any misheard leader name or number before regenerating official Word/PDF."""
    meeting = database.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    ok = database.update_transcript_segment(
        meeting_id=meeting_id,
        chunk_id=payload.chunk_id,
        seg_idx=payload.seg_idx,
        new_text=payload.text,
        new_speaker=payload.speaker,
    )
    if not ok:
        raise HTTPException(status_code=400, detail="មិនអាចកែសម្រួលឃ្លានេះបានទេ។")
    return {"ok": True, "meeting": database.get_meeting(meeting_id)}


@app.websocket("/ws/live/{meeting_id}")
async def ws_live_realtime_captions(websocket: WebSocket, meeting_id: str):
    """
    Pro Realtime WebSocket Live Captions (Upgrade A4 — works on iPhone Safari, Android, Chrome, Edge!):
    - Soniox API key configured -> true <0.5s WebSocket streaming (`wss://stt-rt.soniox.com/transcribe-websocket`)
    - ElevenLabs API key configured -> smooth 5-second PCM WAV bursts to Scribe v2
    - No Pro STT key -> signals `{"mode": "browser"}` and closes cleanly with zero errors!
    """
    token = websocket.cookies.get(security.COOKIE_NAME)
    if not security.verify_session_token(token):
        await websocket.close(code=4401)
        return
    meeting = database.get_meeting(meeting_id)
    if not meeting:
        await websocket.close(code=4404)
        return

    await websocket.accept()
    settings = config.get_effective_settings()
    soniox_key = (settings.get("soniox_api_key") or "").strip()
    el_key = (settings.get("elevenlabs_api_key") or "").strip()

    if not soniox_key and not el_key:
        await websocket.send_json({"mode": "browser", "ready": False})
        await websocket.close()
        return

    # Mode 1: Soniox True <0.5s Realtime WebSocket Streaming
    if soniox_key:
        try:
            import json as _json
            import websockets

            keyterms = ai_engine._get_custom_keyterms_list(settings)
            init_cfg: Dict[str, Any] = {
                "api_key": soniox_key,
                "model": "stt-rt-preview",
                "audio_format": "pcm_s16le",
                "sample_rate": 16000,
                "num_channels": 1,
                "language_hints": ["km", "en"],
                "enable_speaker_diarization": True,
                "enable_endpoint_detection": True,
            }
            if keyterms:
                init_cfg["context"] = ", ".join(keyterms[:50])

            await websocket.send_json({"mode": "soniox_rt", "ready": True})
            async with websockets.connect("wss://stt-rt.soniox.com/transcribe-websocket", open_timeout=15) as upstream:
                await upstream.send(_json.dumps(init_cfg))
                t0 = asyncio.get_running_loop().time()

                async def _client_to_upstream():
                    try:
                        while True:
                            msg = await websocket.receive()
                            if msg.get("bytes"):
                                await upstream.send(msg["bytes"])
                            elif msg.get("text") == "STOP":
                                await upstream.send("")
                                break
                    except WebSocketDisconnect:
                        try:
                            await upstream.send("")
                        except Exception:
                            pass

                async def _upstream_to_client():
                    final_buf: List[str] = []
                    cur_spk = "1"
                    try:
                        async for raw in upstream:
                            data = _json.loads(raw)
                            tokens = data.get("tokens") or []
                            interim_parts: List[str] = []
                            for tk in tokens:
                                txt = str(tk.get("text") or "")
                                if tk.get("speaker"):
                                    cur_spk = str(tk.get("speaker"))
                                if tk.get("is_final"):
                                    final_buf.append(txt)
                                else:
                                    interim_parts.append(txt)
                            interim_txt = "".join(interim_parts).strip()
                            if interim_txt:
                                await websocket.send_json({"type": "interim", "text": interim_txt, "speaker": f"Speaker {cur_spk}"})
                            committed = "".join(final_buf).strip()
                            if committed and (len(committed) >= 45 or committed.endswith(("។", ".", "?", "!")) or data.get("finished")):
                                elapsed = max(0.0, asyncio.get_running_loop().time() - t0)
                                ts = audio_processor.format_timestamp(elapsed)
                                database.append_live_text_segment(
                                    meeting_id=meeting_id,
                                    start_str=ts,
                                    end_str=ts,
                                    speaker_key=f"Speaker {cur_spk}",
                                    role="វាគ្មិន",
                                    text=ai_engine.sanitize_khmer_text(committed),
                                    language="km",
                                )
                                await websocket.send_json({"type": "final", "start": ts, "speaker": f"Speaker {cur_spk}", "text": committed})
                                final_buf.clear()
                    except Exception:
                        pass

                await asyncio.gather(_client_to_upstream(), _upstream_to_client(), return_exceptions=True)
            return
        except Exception as exc:
            logger.warning("Soniox Realtime WS fallback: %s", exc)
            try:
                await websocket.send_json({"mode": "browser", "ready": False, "error": str(exc)[:120]})
                await websocket.close()
            except Exception:
                pass
            return

    # Mode 2: ElevenLabs Scribe v2 Low-Latency Streaming Bursts (every ~5s of 16kHz PCM16)
    import io as _io
    import tempfile as _tf
    import wave as _wave

    await websocket.send_json({"mode": "elevenlabs_rt", "ready": True})
    pcm_buf = bytearray()
    t0 = asyncio.get_running_loop().time()
    CHUNK_BYTES = 16000 * 2 * 5  # 5 seconds @ 16kHz mono 16-bit PCM

    async def _flush_el_pcm(raw_pcm: bytes, start_s: float):
        if len(raw_pcm) < 16000:
            return
        try:
            with _tf.TemporaryDirectory() as td:
                wp = Path(td) / "rt.wav"
                with _wave.open(str(wp), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(raw_pcm)
                if await asyncio.to_thread(audio_processor.is_audio_silent, str(wp)):
                    return
                res = await asyncio.to_thread(ai_engine._transcribe_chunk_elevenlabs, str(wp), start_s, settings)
                for sg in (res.get("segments") or []):
                    txt = (sg.get("text") or "").strip()
                    if not txt:
                        continue
                    ts = audio_processor.format_timestamp(start_s)
                    spk = sg.get("speaker") or "Speaker 1"
                    database.append_live_text_segment(
                        meeting_id=meeting_id,
                        start_str=ts,
                        end_str=ts,
                        speaker_key=spk,
                        role="វាគ្មិន",
                        text=txt,
                        language="km",
                    )
                    await websocket.send_json({"type": "final", "start": ts, "speaker": spk, "text": txt})
        except Exception as exc:
            logger.warning("ElevenLabs RT burst error: %s", exc)

    try:
        while True:
            msg = await websocket.receive()
            if msg.get("bytes"):
                pcm_buf.extend(msg["bytes"])
                if len(pcm_buf) >= CHUNK_BYTES:
                    batch = bytes(pcm_buf)
                    pcm_buf.clear()
                    cur_s = max(0.0, asyncio.get_running_loop().time() - t0 - 5.0)
                    asyncio.create_task(_flush_el_pcm(batch, cur_s))
            elif msg.get("text") == "STOP":
                if len(pcm_buf) >= 16000:
                    cur_s = max(0.0, asyncio.get_running_loop().time() - t0)
                    await _flush_el_pcm(bytes(pcm_buf), cur_s)
                break
    except WebSocketDisconnect:
        pass


@app.post("/api/meetings/{meeting_id}/live/finalize")
async def api_live_finalize(
    meeting_id: str,
    background_tasks: BackgroundTasks,
    manual_notes: Optional[str] = Form(None),
):
    meeting = database.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")

    updates: Dict[str, Any] = {
        "status": "processing",
        "progress": 80,
        "progress_message": "កំពុងសំយោគរបាយការណ៍ផ្លូវការពេញលេញ និងសង្ខេប...",
    }
    if manual_notes is not None:
        updates["manual_notes"] = manual_notes
    database.update_meeting(meeting_id, **updates)

    background_tasks.add_task(_finalize_meeting_bg, meeting_id)
    return {"meeting": database.get_meeting(meeting_id)}


def _finalize_meeting_bg(meeting_id: str) -> None:
    with _ACTIVE_JOBS_LOCK:
        if meeting_id in _ACTIVE_MEETING_JOBS:
            return
        _ACTIVE_MEETING_JOBS.add(meeting_id)
    try:
        # Wait cleanly for any active live chunk transcriber before merging & finalizing
        with _LIVE_WORKERS_LOCK:
            lw = _LIVE_WORKERS.get(meeting_id)
        if lw and lw.is_alive():
            lw.join(timeout=180.0)

        meeting = database.get_meeting(meeting_id)
        if not meeting:
            return

        # Guarantee permanent original audio backup (Server + Telegram Cloud) for every uploaded meeting!
        try:
            uploads_dir = database.DATA_DIR / "uploads"
            audio_processor.ensure_original_backup(uploads_dir, meeting_id, upload_path)
            if (meeting.get("source") or "") not in ("telegram", "telegram_upload"):
                est_d = float(meeting.get("duration_seconds") or 0.0) or audio_processor.get_audio_duration(upload_path)
                _schedule_telegram_audio_backup(upload_path, meeting.get("title") or "សម្លេងបញ្ចូល", est_d)
        except Exception:
            pass

        # 1. FIRST guarantee ALL recorded live audio chunks are merged & preserved in the Audio Vault!
        chunks = database.get_meeting_chunks(meeting_id)
        if not meeting.get("audio_path") or not Path(str(meeting.get("audio_path") or "")).is_file():
            audio_files = [
                ch["file_path"] for ch in chunks
                if ch["chunk_index"] >= 0 and Path(ch["file_path"]).is_file() and Path(ch["file_path"]).stat().st_size > 200
            ]
            if not audio_files:
                cdir = database.DATA_DIR / "chunks" / meeting_id
                if cdir.is_dir():
                    audio_files = [str(p) for p in sorted(cdir.glob("live_*")) if p.is_file() and p.stat().st_size > 200]
            if audio_files:
                try:
                    uploads_dir = database.DATA_DIR / "uploads"
                    merged_out = str(uploads_dir / f"{meeting_id}_live.mp3")
                    merged_path, total_d = audio_processor.merge_audio_files(audio_files, merged_out)
                    audio_processor.ensure_original_backup(uploads_dir, meeting_id, merged_path)
                    database.update_meeting(
                        meeting_id,
                        audio_path=merged_path,
                        duration_seconds=max(float(meeting.get("duration_seconds") or 0), total_d),
                    )
                    logger.info("Preserved full live audio for %s: %s (%.1fs, %d chunks)", meeting_id, merged_path, total_d, len(audio_files))
                    _schedule_telegram_audio_backup(merged_path, meeting.get("title") or "សម្លេងថតផ្ទាល់", total_d)
                except Exception as merge_exc:
                    logger.exception("Failed merging live audio chunks for %s: %s", meeting_id, merge_exc)

        # 2. Smart transcription of pending chunks:
        #    - If Pro STT (Soniox / ElevenLabs) is configured and full merged audio exists:
        #      transcribe continuous 10-min segments (ZERO mid-word cuts on rapid speech + full-meeting Speaker Diarization!).
        #    - Else if Krama 1,568h is available: transcribe pending chunks with Krama Dual-ASR!
        #    - Else (Basic Free Google Speech on Cloud): preserve clean browser live captions instead of polluting them!
        from app import krama_asr
        eff = config.get_effective_settings()
        has_pro_stt = bool((eff.get("soniox_api_key") or "").strip() or (eff.get("elevenlabs_api_key") or "").strip())
        has_strong_asr = has_pro_stt or krama_asr.is_available()

        meeting_now = database.get_meeting(meeting_id) or meeting
        merged_audio_now = str(meeting_now.get("audio_path") or "")
        pro_continuous_done = False
        if has_pro_stt and merged_audio_now and Path(merged_audio_now).is_file():
            try:
                database.update_meeting(
                    meeting_id,
                    progress=55,
                    progress_message="កំពុងស្តាប់សម្លេងដើមពេញលេញដោយម៉ាស៊ីន Pro STT (បំបែកអ្នកនិយាយ & កាត់បន្ថយសម្លេងរំខាន)...",
                )
                pro_dir = database.DATA_DIR / "chunks" / meeting_id / "pro_continuous"
                pro_chunks, _ = audio_processor.split_audio_to_chunks(merged_audio_now, str(pro_dir), segment_seconds=600)
                if pro_chunks:
                    database.clear_meeting_chunks(meeting_id)
                    for pc in pro_chunks:
                        pcid = database.add_chunk(
                            meeting_id,
                            pc["chunk_index"],
                            pc["file_path"],
                            start_sec=pc["start_sec"],
                            duration_sec=pc["duration_sec"],
                            status="processing",
                        )
                        res = ai_engine.transcribe_audio_chunk(
                            pc["file_path"],
                            meeting_type=meeting["meeting_type"],
                            start_sec=pc["start_sec"],
                            duration_sec=float(pc.get("duration_sec") or 0.0),
                            is_live=False,
                        )
                        database.update_chunk(
                            pcid,
                            status="done",
                            transcript_segments=res["segments"],
                            chunk_summary=res["chunk_summary"],
                        )
                        if res["speakers"]:
                            database.upsert_speakers(meeting_id, res["speakers"])
                    pro_continuous_done = True
            except Exception as pro_exc:
                logger.warning("Pro continuous live re-transcribe fallback to per-chunk: %s", pro_exc)

        live_text_chars = sum(
            len(str(seg.get("text", "")).strip())
            for ch in chunks if ch["chunk_index"] < 0
            for seg in (ch.get("transcript_segments") or [])
            if isinstance(seg, dict)
        )
        pending_chunks = [] if pro_continuous_done else [
            ch for ch in chunks
            if ch["chunk_index"] >= 0 and ch["status"] != "done" and Path(ch["file_path"]).exists()
        ]
        if pending_chunks and not has_strong_asr and live_text_chars >= 30:
            for ch in pending_chunks:
                database.update_chunk(ch["id"], status="done", transcript_segments=[], chunk_summary="")
            pending_chunks = []

        if pending_chunks:
            def _do_one(ch: Dict[str, Any]) -> None:
                try:
                    res = ai_engine.transcribe_audio_chunk(
                        ch["file_path"],
                        meeting_type=meeting["meeting_type"],
                        start_sec=ch["start_sec"],
                        duration_sec=float(ch.get("duration_sec") or 0.0),
                        is_live=(meeting.get("source") == "live"),
                    )
                    database.update_chunk(
                        ch["id"],
                        status="done",
                        transcript_segments=res["segments"],
                        chunk_summary=res["chunk_summary"],
                    )
                    if res["speakers"]:
                        database.upsert_speakers(meeting_id, res["speakers"])
                except Exception as exc:
                    database.update_chunk(ch["id"], status="error", error_message=str(exc))

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(pending_chunks))) as pool:
                list(pool.map(_do_one, pending_chunks))

        finished = ai_engine.synthesize_official_report(meeting_id)

        # Auto-send finished Word + PDF report to Telegram Cloud (explicit chat OR owner permanent archive!)
        eff_tg = config.get_effective_settings()
        tg_cid = (meeting.get("telegram_chat_id") or "").strip()
        if not tg_cid and (eff_tg.get("auto_send_telegram_report") or "1") != "0":
            tg_cid = (eff_tg.get("telegram_default_chat_id") or "").strip()
        if tg_cid and (eff_tg.get("telegram_bot_token") or "").strip() and finished and finished.get("status") == "completed":
            try:
                asyncio.run(telegram_bot.send_report_to_telegram(meeting_id, chat_id=tg_cid, mode="full"))
            except Exception as tg_exc:
                logger.warning("Auto-push back to Telegram chat %s failed: %s", tg_cid, tg_exc)
    except Exception as exc:
        logger.exception("Error finalizing meeting %s", meeting_id)
        database.update_meeting(
            meeting_id,
            status="error",
            error_message=str(exc),
            progress_message=f"មានបញ្ហា៖ {exc}",
        )
    finally:
        with _ACTIVE_JOBS_LOCK:
            _ACTIVE_MEETING_JOBS.discard(meeting_id)


# ---------- 25-Hour Audio/Video Upload Pipeline ----------

@app.post("/api/meetings/upload")
async def api_upload_audio(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    title: str = Form(""),
    meeting_type: str = Form("meeting"),
    ministry: str = Form(""),
    department: str = Form(""),
    doc_number: str = Form(""),
    date_str: str = Form(""),
    time_str: str = Form(""),
    location: str = Form(""),
    chairperson: str = Form(""),
    participants_summary: str = Form(""),
    manual_notes: str = Form(""),
    telegram_chat_id: str = Form(""),
):
    """Streams large audio/video files (unlimited GBs / unlimited hours ∞) directly to disk and processes in background."""
    orig_name = file.filename or "audio.mp3"
    ext = Path(orig_name).suffix.lower() or ".mp3"
    final_title = title.strip() or Path(orig_name).stem

    meeting = database.create_meeting(
        title=final_title,
        meeting_type=meeting_type,
        source="telegram_upload" if telegram_chat_id.strip() else "upload",
        ministry=ministry,
        department=department,
        doc_number=doc_number,
        date_str=date_str,
        time_str=time_str,
        location=location,
        chairperson=chairperson,
        participants_summary=participants_summary,
        manual_notes=manual_notes,
        telegram_chat_id=telegram_chat_id.strip(),
        status="processing",
    )

    upload_path = database.DATA_DIR / "uploads" / f"{meeting['id']}{ext}"
    async with aiofiles.open(upload_path, "wb") as out:
        while True:
            chunk = await file.read(4 * 1024 * 1024)  # 4MB fast streaming chunks
            if not chunk:
                break
            await out.write(chunk)

    database.update_meeting(
        meeting["id"],
        audio_path=str(upload_path),
        progress=5,
        progress_message="បានផ្ទុកឯកសាររួចរាល់ — កំពុងរៀបចំសម្លេងល្បឿនលឿន...",
    )
    background_tasks.add_task(_process_uploaded_audio_bg, meeting["id"], str(upload_path))
    return {"meeting": database.get_meeting(meeting["id"])}


def _process_uploaded_audio_bg(meeting_id: str, upload_path: str) -> None:
    with _ACTIVE_JOBS_LOCK:
        if meeting_id in _ACTIVE_MEETING_JOBS:
            return
        _ACTIVE_MEETING_JOBS.add(meeting_id)

    try:
        settings = config.get_effective_settings()
        chunk_min = int(settings.get("upload_chunk_minutes", "10") or "10")
        chunk_dir = database.DATA_DIR / "chunks" / meeting_id
        meeting = database.get_meeting(meeting_id)
        if not meeting:
            return

        # Guarantee permanent original audio backup (Server + Telegram Cloud) for every uploaded meeting!
        try:
            uploads_dir = database.DATA_DIR / "uploads"
            audio_processor.ensure_original_backup(uploads_dir, meeting_id, upload_path)
            if (meeting.get("source") or "") not in ("telegram", "telegram_upload"):
                est_d = float(meeting.get("duration_seconds") or 0.0) or audio_processor.get_audio_duration(upload_path)
                _schedule_telegram_audio_backup(upload_path, meeting.get("title") or "សម្លេងបញ្ចូល", est_d)
        except Exception:
            pass

        # Smart Auto-Resume: reuse already-split chunks & completed transcripts if resuming!
        existing_db_chunks = [c for c in database.get_meeting_chunks(meeting_id) if c["chunk_index"] >= 0]
        existing_by_idx = {c["chunk_index"]: c for c in existing_db_chunks}
        disk_chunk_files = sorted(chunk_dir.glob("chunk_*.*")) if chunk_dir.exists() else []

        work_items: List[Dict[str, Any]] = []
        if disk_chunk_files and any(c["status"] == "done" for c in existing_db_chunks):
            total_dur = float(meeting.get("duration_seconds") or 0.0) or audio_processor.get_audio_duration(upload_path)
            seg_est = (
                float(existing_by_idx[0]["duration_sec"])
                if 0 in existing_by_idx and float(existing_by_idx[0].get("duration_sec") or 0) > 0
                else float(chunk_min * 60)
            )
            for idx, cf in enumerate(disk_chunk_files):
                if idx in existing_by_idx:
                    row = existing_by_idx[idx]
                    work_items.append(
                        {
                            "cid": row["id"],
                            "chunk_index": idx,
                            "file_path": row["file_path"] if Path(row["file_path"]).exists() else str(cf),
                            "start_sec": float(row["start_sec"]),
                            "duration_sec": float(row["duration_sec"]),
                            "done": row["status"] == "done",
                        }
                    )
                else:
                    st = float(idx * seg_est)
                    dur = max(0.0, total_dur - st) if idx == len(disk_chunk_files) - 1 and total_dur > st else seg_est
                    cid = database.add_chunk(meeting_id, idx, str(cf), st, dur, status="pending")
                    work_items.append(
                        {
                            "cid": cid,
                            "chunk_index": idx,
                            "file_path": str(cf),
                            "start_sec": st,
                            "duration_sec": dur,
                            "done": False,
                        }
                    )
            total_chunks = len(work_items)
            done_so_far = sum(1 for w in work_items if w["done"])
            database.update_meeting(
                meeting_id,
                duration_seconds=total_dur,
                total_chunks=total_chunks,
                processed_chunks=done_so_far,
                progress=15 + int((done_so_far / max(1, total_chunks)) * 73),
                progress_message=f"បន្តវិភាគសម្លេងល្បឿនលឿន (4x Parallel)៖ រួចរាល់ {done_so_far}/{total_chunks} ផ្នែក...",
            )
        else:
            database.update_meeting(
                meeting_id,
                progress=10,
                progress_message="កំពុងបំបែកសម្លេងល្បឿនលឿន Turbo (គាំទ្រមិនកំណត់ម៉ោង ∞)...",
            )
            chunks, total_dur = audio_processor.split_audio_to_chunks(
                upload_path, str(chunk_dir), chunk_minutes=chunk_min
            )
            total_chunks = len(chunks)
            for ch in chunks:
                cid = database.add_chunk(
                    meeting_id,
                    ch["chunk_index"],
                    ch["file_path"],
                    ch["start_sec"],
                    ch["duration_sec"],
                    status="pending",
                )
                work_items.append(
                    {
                        "cid": cid,
                        "chunk_index": ch["chunk_index"],
                        "file_path": ch["file_path"],
                        "start_sec": ch["start_sec"],
                        "duration_sec": ch["duration_sec"],
                        "done": False,
                    }
                )
            database.update_meeting(
                meeting_id,
                duration_seconds=total_dur,
                total_chunks=total_chunks,
                processed_chunks=0,
                progress=15,
                progress_message=f"បានបំបែកជា {total_chunks} ផ្នែក — កំពុងស្តាប់ & បកប្រែល្បឿនលឿន (3x Parallel Pro)...",
            )

        todo_items = [w for w in work_items if not w["done"]]
        total_chunks = len(work_items)
        done_count = sum(1 for w in work_items if w["done"])
        progress_lock = threading.Lock()
        mtype = meeting["meeting_type"]

        def _transcribe_one(item: Dict[str, Any]) -> None:
            nonlocal done_count
            database.update_chunk(item["cid"], status="processing")
            res = ai_engine.transcribe_audio_chunk(
                item["file_path"],
                meeting_type=mtype,
                start_sec=item["start_sec"],
                duration_sec=float(item.get("duration_sec") or 0.0),
            )
            database.update_chunk(
                item["cid"],
                status="done",
                transcript_segments=res["segments"],
                chunk_summary=res["chunk_summary"],
            )
            if res["speakers"]:
                database.upsert_speakers(meeting_id, res["speakers"])

            with progress_lock:
                done_count += 1
                pct = 15 + int((done_count / max(1, total_chunks)) * 73)
                database.update_meeting(
                    meeting_id,
                    processed_chunks=done_count,
                    progress=pct,
                    progress_message=f"កំពុងវិភាគសម្លេងល្បឿនលឿន (3x Parallel Pro)៖ រួចរាល់ {done_count}/{total_chunks} ផ្នែក...",
                )

        if todo_items:
            import time as _time
            # 2 parallel workers with gentle stagger keeps flagship gemini-3.5-flash inside Free Tier RPM with 0 429s!
            max_workers = min(2, len(todo_items))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = []
                for idx_i, item in enumerate(todo_items):
                    if idx_i > 0 and idx_i < max_workers:
                        _time.sleep(2.5)
                    futures.append(pool.submit(_transcribe_one, item))
                for fut in concurrent.futures.as_completed(futures):
                    fut.result()  # propagate real errors cleanly

        database.update_meeting(
            meeting_id,
            progress=90,
            progress_message="កំពុងរៀបចំរបាយការណ៍ផ្លូវការទាំង ៣ កម្រិត (សង្ខេបខ្លី / សង្ខេប / ពេញលេញ)...",
        )
        finished = ai_engine.synthesize_official_report(meeting_id)

        # Auto-send finished Word + PDF report to Telegram Cloud (explicit chat OR owner permanent archive!)
        eff_tg = config.get_effective_settings()
        tg_cid = (meeting.get("telegram_chat_id") or "").strip()
        if not tg_cid and (eff_tg.get("auto_send_telegram_report") or "1") != "0":
            tg_cid = (eff_tg.get("telegram_default_chat_id") or "").strip()
        if tg_cid and (eff_tg.get("telegram_bot_token") or "").strip() and finished and finished.get("status") == "completed":
            try:
                asyncio.run(telegram_bot.send_report_to_telegram(meeting_id, chat_id=tg_cid, mode="full"))
            except Exception as tg_exc:
                logger.warning("Auto-push back to Telegram chat %s failed: %s", tg_cid, tg_exc)

    except Exception as exc:
        logger.exception("Upload processing error for %s", meeting_id)
        database.update_meeting(
            meeting_id,
            status="error",
            error_message=str(exc),
            progress_message=f"មានបញ្ហា៖ {exc}",
        )
    finally:
        with _ACTIVE_JOBS_LOCK:
            _ACTIVE_MEETING_JOBS.discard(meeting_id)


@app.post("/api/meetings/{meeting_id}/regenerate")
async def api_regenerate_report(meeting_id: str, background_tasks: BackgroundTasks):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    database.update_meeting(
        meeting_id,
        status="processing",
        progress=85,
        progress_message="កំពុងរៀបចំរបាយការណ៍ឡើងវិញតាមព័ត៌មានថ្មី...",
    )
    background_tasks.add_task(_finalize_meeting_bg, meeting_id)
    return {"meeting": database.get_meeting(meeting_id)}


# ---------- Speakers & Action Items ----------

@app.patch("/api/speakers/{speaker_id}")
async def api_update_speaker(speaker_id: int, payload: SpeakerUpdateRequest):
    mid = database.update_speaker_by_id(speaker_id, payload.display_name.strip(), payload.role.strip())
    if mid:
        ai_engine.sync_report_speakers(mid)
    return {"ok": True}


@app.post("/api/meetings/{meeting_id}/speakers")
async def api_add_speaker(meeting_id: str, payload: SpeakerUpdateRequest):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    if not payload.display_name.strip():
        raise HTTPException(status_code=400, detail="សូមបញ្ចូលឈ្មោះ ឬគោរមងារអ្នកនិយាយ។")
    sp = database.add_manual_speaker(meeting_id, payload.display_name, payload.role)
    ai_engine.sync_report_speakers(meeting_id)
    return {"speaker": sp}


@app.patch("/api/action-items/{item_id}")
async def api_toggle_action(item_id: int, payload: ActionToggleRequest):
    database.toggle_action_item(item_id, payload.status)
    return {"ok": True}


# ---------- Official Export (DOCX / PDF / Print Preview) & Telegram Push ----------

@app.patch("/api/meetings/{meeting_id}/report-content")
async def api_update_report_content(meeting_id: str, payload: ReportContentUpdateRequest):
    """Inline direct editor for report sections (Smean Scribe / Brachum style) — updates all 3 tiers & exports immediately."""
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    rd = dict(m.get("report_data") or {})
    if payload.brief_bullets is not None:
        rd["brief_bullets"] = [str(x).strip() for x in payload.brief_bullets if str(x).strip()]
    if payload.executive_summary is not None:
        rd["executive_summary"] = payload.executive_summary.strip()
    if payload.decisions is not None:
        rd["decisions"] = [str(x).strip() for x in payload.decisions if str(x).strip()]
    if payload.recommendations is not None:
        rd["recommendations"] = [str(x).strip() for x in payload.recommendations if str(x).strip()]
    if payload.closing_remarks is not None:
        rd["closing_remarks"] = payload.closing_remarks.strip()

    brief_md, sum_md, full_md = ai_engine.build_markdown_reports(m, rd)
    import json as _json
    updated = database.update_meeting(
        meeting_id,
        brief_report=brief_md,
        summary_report=sum_md,
        full_report=full_md,
        report_json=_json.dumps(rd, ensure_ascii=False),
    )
    return {"meeting": updated}


@app.get("/api/meetings/{meeting_id}/audio")
async def api_meeting_audio(meeting_id: str):
    """Streams the meeting's audio file for built-in playback (Brachum.ai style)."""
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    audio_p = Path(m.get("audio_path") or "")
    if not audio_p.is_file():
        # Fallback to first valid audio chunk if live recorded
        chunks = database.get_meeting_chunks(meeting_id)
        for ch in chunks:
            cp = Path(ch.get("file_path") or "")
            if cp.is_file() and ch["chunk_index"] >= 0:
                audio_p = cp
                break
    if not audio_p.is_file():
        raise HTTPException(status_code=404, detail="មិនមានឯកសារសម្លេងសម្រាប់ស្តាប់ឡើងវិញទេ។")
    return FileResponse(path=str(audio_p), filename=audio_p.name)


@app.get("/api/meetings/{meeting_id}/export/srt")
async def api_export_srt(meeting_id: str):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    path = await asyncio.to_thread(exporter.export_srt, m)
    return FileResponse(path=str(path), filename=path.name, media_type="text/plain; charset=utf-8")


@app.get("/api/meetings/{meeting_id}/export/txt")
async def api_export_txt(meeting_id: str):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    path = await asyncio.to_thread(exporter.export_txt, m)
    return FileResponse(path=str(path), filename=path.name, media_type="text/plain; charset=utf-8")


@app.get("/api/meetings/{meeting_id}/export/excel")
async def api_export_excel(meeting_id: str):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    path = await asyncio.to_thread(exporter.export_excel_csv, m)
    return FileResponse(path=str(path), filename=path.name, media_type="text/csv; charset=utf-8")


@app.get("/api/meetings/{meeting_id}/export/docx")
async def api_export_docx(
    meeting_id: str,
    mode: str = Query("full"),
    include_transcript: bool = Query(False),
):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    if mode not in ("brief", "summary", "full"):
        mode = "full"
    path = await asyncio.to_thread(exporter.export_docx, m, mode, include_transcript)
    return FileResponse(
        path=str(path),
        filename=path.name,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@app.get("/api/meetings/{meeting_id}/export/pdf")
async def api_export_pdf(
    meeting_id: str,
    mode: str = Query("full"),
    include_transcript: bool = Query(False),
):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    if mode not in ("brief", "summary", "full"):
        mode = "full"
    try:
        path = await asyncio.to_thread(exporter.export_pdf, m, mode, include_transcript)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    return FileResponse(
        path=str(path),
        filename=path.name,
        media_type="application/pdf",
    )


@app.get("/api/meetings/{meeting_id}/preview", response_class=HTMLResponse)
async def api_preview_html(
    meeting_id: str,
    mode: str = Query("full"),
    include_transcript: bool = Query(False),
):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    if mode not in ("brief", "summary", "full"):
        mode = "full"
    html_str = exporter.build_official_html(m, mode=mode, include_transcript=include_transcript)
    # Replace local file:// font URLs with web /static/fonts/ URLs for browser preview
    html_str = html_str.replace(
        (BASE_DIR / "static" / "fonts" / "KhmerOSmuollight.ttf").resolve().as_uri(),
        "/static/fonts/KhmerOSmuollight.ttf",
    ).replace(
        (BASE_DIR / "static" / "fonts" / "KhmerOSsiemreap.ttf").resolve().as_uri(),
        "/static/fonts/KhmerOSsiemreap.ttf",
    )
    return HTMLResponse(html_str)


@app.post("/api/meetings/{meeting_id}/send-telegram")
async def api_send_telegram(meeting_id: str, payload: SendTelegramRequest):
    try:
        res = await telegram_bot.send_report_to_telegram(
            meeting_id=meeting_id,
            chat_id=payload.chat_id,
            mode=payload.mode,
            include_transcript=payload.include_transcript,
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------- Custom Glossary ----------

@app.get("/api/glossary")
async def api_list_glossary():
    return {"glossary": database.list_glossary()}


@app.post("/api/glossary")
async def api_add_glossary(payload: GlossaryAddRequest):
    if not payload.term.strip():
        raise HTTPException(status_code=400, detail="សូមបញ្ចូលពាក្យ ឬឈ្មោះ។")
    item = database.add_glossary_term(payload.term, payload.category, payload.notes)
    return {"item": item}


@app.delete("/api/glossary/{term_id}")
async def api_delete_glossary(term_id: int):
    database.delete_glossary_term(term_id)
    return {"deleted": True}


# ---------- Interactive AI Chat ----------

@app.get("/api/chat")
async def api_get_chat(meeting_id: Optional[str] = Query(None)):
    return {"messages": database.get_chat_messages(meeting_id)}


@app.post("/api/chat")
async def api_post_chat(payload: ChatRequest):
    if not payload.question.strip():
        raise HTTPException(status_code=400, detail="សូមបញ្ចូលសំណួរ។")
    reply = await asyncio.to_thread(
        ai_engine.chat_with_meetings, payload.question.strip(), payload.meeting_id
    )
    return {"reply": reply, "messages": database.get_chat_messages(payload.meeting_id)}


# ---------- Pro Audio Recordings Vault & Non-Destructive Audio Editor Studio ----------

@app.get("/api/recordings")
async def api_list_recordings():
    """Lists all permanently saved audio recordings across Live Recording, Upload, and Telegram Bot."""
    uploads_dir = database.DATA_DIR / "uploads"
    meetings = database.list_meetings(limit=500)
    items: List[Dict[str, Any]] = []
    for m in meetings:
        apath = (m.get("audio_path") or "").strip()
        p = Path(apath) if apath else None
        if not p or not p.is_file():
            # Fallback: if a live recording has chunks on disk but wasn't merged yet, keep it discoverable!
            chunks = database.get_meeting_chunks(m["id"])
            has_chunk_audio = any(c.get("file_path") and Path(c["file_path"]).is_file() for c in chunks)
            if not has_chunk_audio:
                continue
            size_mb = round(sum(Path(c["file_path"]).stat().st_size for c in chunks if c.get("file_path") and Path(c["file_path"]).is_file()) / (1024 * 1024), 2)
        else:
            size_mb = round(p.stat().st_size / (1024 * 1024), 2)
        backup = audio_processor.get_original_backup_path(uploads_dir, m["id"])
        items.append(
            {
                "id": m["id"],
                "title": m["title"],
                "meeting_type": m["meeting_type"],
                "source": m.get("source") or "upload",
                "status": m["status"],
                "date_str": m["date_str"],
                "time_str": m["time_str"],
                "duration_seconds": float(m.get("duration_seconds") or 0.0),
                "file_size_mb": size_mb,
                "has_original_backup": bool(backup),
                "has_audio_file": bool(p and p.is_file()),
                "audio_url": f"/api/meetings/{m['id']}/audio",
            }
        )
    return {"recordings": items}


@app.get("/api/meetings/{meeting_id}/waveform")
async def api_meeting_waveform(meeting_id: str, bars: int = Query(240, ge=40, le=500)):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    apath = (m.get("audio_path") or "").strip()
    uploads_dir = database.DATA_DIR / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    # Auto-merge live chunks on demand if audio_path not yet merged
    if not apath or not Path(apath).is_file():
        chunks = database.get_meeting_chunks(meeting_id)
        files = [c["file_path"] for c in chunks if c.get("file_path") and Path(c["file_path"]).is_file()]
        if not files:
            raise HTTPException(status_code=404, detail="មិនទាន់មានឯកសារសម្លេងសម្រាប់កិច្ចប្រជុំនេះទេ។")
        merged_dst = str(uploads_dir / f"{meeting_id}_live.mp3")
        apath, dur = await asyncio.to_thread(audio_processor.merge_audio_files, files, merged_dst)
        database.update_meeting(meeting_id, audio_path=apath, duration_seconds=dur)

    dur, peaks = await asyncio.to_thread(audio_processor.compute_waveform_peaks, apath, bars)
    p = Path(apath)
    backup = audio_processor.get_original_backup_path(uploads_dir, meeting_id)
    return {
        "meeting_id": meeting_id,
        "title": m["title"],
        "duration": dur,
        "peaks": peaks,
        "file_size_mb": round(p.stat().st_size / (1024 * 1024), 2) if p.is_file() else 0.0,
        "has_original_backup": bool(backup),
        "audio_url": f"/api/meetings/{meeting_id}/audio?t={int(p.stat().st_mtime) if p.is_file() else 0}",
    }


@app.post("/api/meetings/{meeting_id}/audio/edit")
async def api_edit_meeting_audio(meeting_id: str, payload: AudioEditRequest):
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    apath = (m.get("audio_path") or "").strip()
    if not apath or not Path(apath).is_file():
        raise HTTPException(status_code=404, detail="មិនមានឯកសារសម្លេងសម្រាប់កាត់តទេ។")

    uploads_dir = database.DATA_DIR / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    action = (payload.action or "").strip().lower()

    if action == "restore_original":
        backup = audio_processor.get_original_backup_path(uploads_dir, meeting_id)
        if not backup:
            raise HTTPException(status_code=400, detail="មិនទាន់មានឯកសារសម្លេងដើមបម្រុងទុកទេ (សម្លេងនេះជាសម្លេងដើមស្រាប់)។")
        ext = backup.suffix.lower() or ".mp3"
        restored = uploads_dir / f"{meeting_id}_restored{ext}"
        import shutil as _sh
        _sh.copy2(str(backup), str(restored))
        dur = await asyncio.to_thread(audio_processor.get_audio_duration, str(restored))
        database.update_meeting(meeting_id, audio_path=str(restored), duration_seconds=dur)
        return {"ok": True, "action": action, "duration": dur, "meeting": database.get_meeting(meeting_id)}

    # Always preserve untouched original backup BEFORE first edit!
    await asyncio.to_thread(audio_processor.ensure_original_backup, uploads_dir, meeting_id, apath)
    import time as _t
    stamp = int(_t.time() * 1000)
    out_mp3 = str(uploads_dir / f"{meeting_id}_edit_{stamp}.mp3")

    try:
        if action == "trim":
            new_path, new_dur = await asyncio.to_thread(
                audio_processor.trim_audio, apath, out_mp3, payload.start_sec, payload.end_sec
            )
        elif action == "cut_region":
            new_path, new_dur = await asyncio.to_thread(
                audio_processor.cut_remove_region, apath, out_mp3, payload.start_sec, payload.end_sec
            )
        elif action == "remove_silence":
            new_path, new_dur = await asyncio.to_thread(
                audio_processor.remove_long_silences, apath, out_mp3, payload.noise_db, payload.min_silence
            )
        elif action == "enhance":
            new_path, new_dur = await asyncio.to_thread(
                audio_processor.enhance_studio_audio, apath, out_mp3, payload.gain_db, payload.denoise, payload.far_field
            )
        elif action == "split":
            part2_title = (payload.new_title or f"{m['title']} (ភាគទី ២)").strip()
            m2 = database.create_meeting(
                title=part2_title,
                meeting_type=m["meeting_type"],
                source="studio",
                status="completed",
            )
            part2_mp3 = str(uploads_dir / f"{m2['id']}_split_{stamp}.mp3")
            d1, d2 = await asyncio.to_thread(
                audio_processor.split_audio_at_point, apath, out_mp3, part2_mp3, payload.split_sec
            )
            database.update_meeting(meeting_id, audio_path=out_mp3, duration_seconds=d1)
            database.update_meeting(m2["id"], audio_path=part2_mp3, duration_seconds=d2, progress=100, progress_message="បានបំបែកពីឃ្លាំងសម្លេង — ចុចបង្កើតរបាយការណ៍ពេលត្រូវការ!")
            return {
                "ok": True,
                "action": "split",
                "duration": d1,
                "part2_meeting": database.get_meeting(m2["id"]),
                "meeting": database.get_meeting(meeting_id),
            }
        else:
            raise HTTPException(status_code=400, detail=f"មិនស្គាល់សកម្មភាពកាត់ត៖ {action}")
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    database.update_meeting(meeting_id, audio_path=new_path, duration_seconds=new_dur)
    return {"ok": True, "action": action, "duration": new_dur, "meeting": database.get_meeting(meeting_id)}


@app.post("/api/meetings/{meeting_id}/audio/append")
async def api_append_meeting_audio(meeting_id: str, file: UploadFile = File(...)):
    """Seamlessly appends/merges another uploaded audio file onto an existing saved recording."""
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    apath = (m.get("audio_path") or "").strip()
    if not apath or not Path(apath).is_file():
        raise HTTPException(status_code=404, detail="មិនមានឯកសារសម្លេងដើមសម្រាប់ភ្ជាប់ទេ។")

    uploads_dir = database.DATA_DIR / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(audio_processor.ensure_original_backup, uploads_dir, meeting_id, apath)

    import time as _t
    stamp = int(_t.time() * 1000)
    ext = Path(file.filename or "extra.mp3").suffix.lower() or ".mp3"
    extra_path = uploads_dir / f"{meeting_id}_extra_{stamp}{ext}"
    async with aiofiles.open(extra_path, "wb") as out_f:
        while True:
            blk = await file.read(1024 * 1024)
            if not blk:
                break
            await out_f.write(blk)

    merged_out = str(uploads_dir / f"{meeting_id}_merged_{stamp}.mp3")
    try:
        new_path, new_dur = await asyncio.to_thread(
            audio_processor.merge_audio_files, [apath, str(extra_path)], merged_out
        )
    finally:
        try:
            extra_path.unlink()
        except Exception:
            pass

    database.update_meeting(meeting_id, audio_path=new_path, duration_seconds=new_dur)
    return {"ok": True, "duration": new_dur, "meeting": database.get_meeting(meeting_id)}


@app.post("/api/meetings/{meeting_id}/audio/retranscribe")
async def api_retranscribe_edited_audio(meeting_id: str):
    """Clears old chunks and re-transcribes the edited audio with Dual-ASR + Zero-Fabrication 3-Tier Report!"""
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    apath = (m.get("audio_path") or "").strip()
    if not apath or not Path(apath).is_file():
        raise HTTPException(status_code=404, detail="មិនមានឯកសារសម្លេងសម្រាប់បង្កើតរបាយការណ៍ទេ។")

    import shutil as _sh
    database.clear_meeting_chunks(meeting_id)
    chunk_dir = database.DATA_DIR / "chunks" / meeting_id
    if chunk_dir.exists():
        _sh.rmtree(chunk_dir, ignore_errors=True)
    database.update_meeting(
        meeting_id,
        status="processing",
        progress=5,
        processed_chunks=0,
        total_chunks=0,
        progress_message="កំពុងស្តាប់សម្លេងកាត់តថ្មី (Dual-ASR + Zero-Fabrication)...",
    )
    _schedule_bg_thread(_process_uploaded_audio_bg, meeting_id, apath)
    return {"ok": True, "meeting": database.get_meeting(meeting_id)}


@app.post("/api/meetings/{meeting_id}/audio/send-telegram")
async def api_send_audio_to_telegram(meeting_id: str):
    """Sends the saved/edited audio file directly to the user's connected Telegram Bot chat."""
    m = database.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="រកមិនឃើញកិច្ចប្រជុំនេះទេ។")
    apath = (m.get("audio_path") or "").strip()
    if not apath or not Path(apath).is_file():
        raise HTTPException(status_code=404, detail="មិនមានឯកសារសម្លេងទេ។")
    settings = config.get_effective_settings()
    token = (settings.get("telegram_bot_token") or "").strip()
    chat_id = (settings.get("telegram_default_chat_id") or "").strip()
    if not token or not chat_id:
        raise HTTPException(status_code=400, detail="សូមភ្ជាប់ Telegram Bot & Chat ID ជាមុនសិន!")
    p = Path(apath)
    if p.stat().st_size > 48 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="ឯកសារសម្លេងធំលើស 48MB — សូមទាញយកផ្ទាល់ពីកម្មវិធី ឬបំបែកជាភាគៗក្នុង Audio Studio!")
    import httpx as _hx
    async with _hx.AsyncClient(timeout=120.0) as client:
        with open(p, "rb") as f:
            r = await client.post(
                f"https://api.telegram.org/bot{token}/sendAudio",
                data={"chat_id": chat_id, "title": m["title"], "caption": f"🎵 សម្លេងកិច្ចប្រជុំ៖ {m['title']}"},
                files={"audio": (p.name, f, "audio/mpeg")},
            )
        if r.status_code != 200:
            raise HTTPException(status_code=500, detail=f"Telegram sendAudio error: {r.text[:250]}")
    return {"ok": True, "chat_id": chat_id}
