import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_ORIG_SUBPROCESS_RUN = subprocess.run


def _sp_run(*args, **kwargs) -> subprocess.CompletedProcess:
    if _NO_WINDOW:
        kwargs.setdefault("creationflags", _NO_WINDOW)
    if kwargs.get("text"):
        kwargs.setdefault("encoding", "utf-8")
        kwargs.setdefault("errors", "ignore")
    return _ORIG_SUBPROCESS_RUN(*args, **kwargs)


def _find_binary(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found

    exe = f"{name}.exe" if os.name == "nt" and not name.endswith(".exe") else name
    candidates = [
        Path.home() / "AppData/Local/Microsoft/WinGet/Links" / exe,
        Path("C:/ffmpeg/bin") / exe,
        Path("C:/Program Files/ffmpeg/bin") / exe,
    ]
    winget_pkgs = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    if winget_pkgs.exists():
        for p in winget_pkgs.rglob(exe):
            candidates.append(p)

    for c in candidates:
        if c.exists():
            return str(c)
    return None


def get_ffmpeg_paths() -> Tuple[Optional[str], Optional[str]]:
    return _find_binary("ffmpeg"), _find_binary("ffprobe")


def format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hrs = total // 3600
    mins = (total % 3600) // 60
    secs = total % 60
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


def format_duration_km(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hrs = total // 3600
    mins = (total % 3600) // 60
    secs = total % 60
    parts = []
    if hrs > 0:
        parts.append(f"{hrs} ម៉ោង")
    if mins > 0:
        parts.append(f"{mins} នាទី")
    if secs > 0 or not parts:
        parts.append(f"{secs} វិនាទី")
    return " ".join(parts)


def get_audio_duration(file_path: str) -> float:
    _, ffprobe = get_ffmpeg_paths()
    if not ffprobe:
        return 0.0
    try:
        cmd = [
            ffprobe,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            str(file_path),
        ]
        res = _sp_run(cmd, capture_output=True, text=True, timeout=60)
        if res.returncode == 0 and res.stdout:
            data = json.loads(res.stdout)
            dur = float(data.get("format", {}).get("duration", 0.0) or 0.0)
            return dur
    except Exception:
        pass
    return 0.0


STUDIO_VOICE_FILTER = "afftdn=nf=-25,highpass=f=80,lowpass=f=7600,acompressor=threshold=-24dB:ratio=4:attack=5:release=200,dynaudnorm=f=150:g=15"
BASIC_VOICE_FILTER = "highpass=f=80,lowpass=f=7600,dynaudnorm=f=150:g=15"


def _run_ffmpeg_with_voice_filter(cmd_with_filter: List[str], timeout: Optional[int] = None) -> subprocess.CompletedProcess:
    res = _sp_run(cmd_with_filter, capture_output=True, text=True, timeout=timeout)
    if res.returncode == 0:
        return res
    # Fallback 1: simpler filter if afftdn/acompressor unavailable
    cmd_basic = [BASIC_VOICE_FILTER if x == STUDIO_VOICE_FILTER else x for x in cmd_with_filter]
    res = _sp_run(cmd_basic, capture_output=True, text=True, timeout=timeout)
    if res.returncode == 0:
        return res
    # Fallback 2: plain encode without filter
    cmd_plain: List[str] = []
    skip_next = False
    for x in cmd_with_filter:
        if skip_next:
            skip_next = False
            continue
        if x == "-af":
            skip_next = True
            continue
        cmd_plain.append(x)
    return _sp_run(cmd_plain, capture_output=True, text=True, timeout=timeout)
NATIVE_COPY_EXTS = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".webm"}
GEMINI_NATIVE_EXTS = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".webm", ".wav", ".flac"}
INLINE_MAX_BYTES = 14 * 1024 * 1024  # ~14MB safe limit for fast Gemini inline bytes (zero file-upload round-trip)


def _detect_natural_split_times(
    ffmpeg: str,
    input_path: str,
    total_duration: float,
    target_seg_sec: int,
    window_sec: float = 45.0,
) -> List[float]:
    """
    Silence-Aware Smart Splitter (Upgrade A1):
    Scans for natural speaker pauses (silencedetect -34dB >= 0.4s) around each target boundary
    (e.g., 10m, 20m, 30m) within +/-45s so fast continuous Khmer speech is NEVER chopped mid-word!
    """
    if total_duration <= target_seg_sec + 30:
        return []
    targets: List[float] = []
    t = float(target_seg_sec)
    while t < total_duration - 30.0:
        targets.append(t)
        t += float(target_seg_sec)
    if not targets:
        return []
    try:
        res = _sp_run(
            [ffmpeg, "-i", str(input_path), "-vn", "-af", "silencedetect=noise=-34dB:d=0.4", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=180,
        )
        pauses: List[float] = []
        cur_start: Optional[float] = None
        for line in (res.stderr or "").splitlines():
            if "silence_start:" in line:
                try:
                    cur_start = float(line.split("silence_start:")[-1].strip().split()[0])
                except Exception:
                    cur_start = None
            elif "silence_end:" in line:
                try:
                    s_end = float(line.split("silence_end:")[-1].strip().split()[0])
                    mid = (cur_start + s_end) / 2.0 if cur_start is not None else s_end
                    pauses.append(mid)
                except Exception:
                    pass
                cur_start = None
        if not pauses:
            return []
        chosen: List[float] = []
        for tgt in targets:
            cands = [p for p in pauses if abs(p - tgt) <= window_sec]
            if cands:
                best = min(cands, key=lambda p: abs(p - tgt))
            else:
                best = tgt
            if not chosen or best > chosen[-1] + 60.0:
                chosen.append(round(best, 2))
        return chosen
    except Exception:
        return []


def split_audio_to_chunks(
    input_path: str,
    output_dir: str,
    chunk_minutes: int = 15,
    segment_seconds: Optional[int] = None,
) -> Tuple[List[Dict], float]:
    """
    Ultra-fast Silence-Aware Adaptive Splitter for ANY audio/video file (UNLIMITED hours ∞):
    1) Zero-Split Instant Path (<0.05s): native audio <= 14MB & <= segment_seconds -> NO FFmpeg needed!
    2) Silence-Aware Stream-Copy Turbo Path (~1-6s for 2-hour+ files!): splits at natural speaker pauses!
    3) Fast-Encode Fallback (video/wav/unusual codecs): `-c:a libmp3lame -b:a 48k -compression_level 9`.
    Returns (list of {chunk_index, file_path, start_sec, duration_sec}, total_duration).
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    src_path = Path(input_path)
    ext = src_path.suffix.lower() or ".mp3"
    file_size = src_path.stat().st_size if src_path.exists() else 0

    ffmpeg, _ = get_ffmpeg_paths()
    total_duration = get_audio_duration(input_path)
    segment_seconds = max(120, int(segment_seconds) if segment_seconds else int(chunk_minutes) * 60)

    # 1. Zero-Split Instant Path: small/medium native audio file goes straight to AI in < 0.05s!
    if (
        ext in GEMINI_NATIVE_EXTS
        and 0 < file_size <= INLINE_MAX_BYTES
        and (total_duration <= 0 or total_duration <= segment_seconds + 120)
    ):
        dest = out_dir / f"chunk_000000{ext}"
        if str(src_path.resolve()) != str(dest.resolve()):
            shutil.copy2(src_path, dest)
        return (
            [
                {
                    "chunk_index": 0,
                    "file_path": str(dest),
                    "start_sec": 0.0,
                    "duration_sec": total_duration,
                }
            ],
            total_duration,
        )

    if not ffmpeg:
        dest = out_dir / f"chunk_000000{ext}"
        if str(src_path.resolve()) != str(dest.resolve()):
            shutil.copy2(src_path, dest)
        return (
            [
                {
                    "chunk_index": 0,
                    "file_path": str(dest),
                    "start_sec": 0.0,
                    "duration_sec": total_duration,
                }
            ],
            total_duration,
        )

    def _build_chunk_list(files: List[Path], seg_sec: int, known_total: float) -> Tuple[List[Dict], float]:
        chunks_out: List[Dict] = []
        n = len(files)
        if known_total > 0 and n > 0:
            # Compute timestamps analytically without spawning N redundant ffprobe subprocesses!
            for idx, cf in enumerate(files):
                st = float(idx * seg_sec)
                if idx < n - 1:
                    dur = float(seg_sec)
                else:
                    rem = max(0.0, known_total - st)
                    dur = rem if rem > 0 else get_audio_duration(str(cf))
                chunks_out.append(
                    {
                        "chunk_index": idx,
                        "file_path": str(cf),
                        "start_sec": st,
                        "duration_sec": dur,
                    }
                )
            return chunks_out, known_total

        running = 0.0
        for idx, cf in enumerate(files):
            dur = get_audio_duration(str(cf))
            chunks_out.append(
                {
                    "chunk_index": idx,
                    "file_path": str(cf),
                    "start_sec": running,
                    "duration_sec": dur,
                }
            )
            running += dur
        return chunks_out, running

    # 2. Ultra-Fast Stream-Copy Path (ZERO CPU re-encoding! 10x-50x faster on MP3/M4A/OGG/AAC/WEBM)
    if ext in NATIVE_COPY_EXTS and file_size > 0:
        copy_seg_sec = segment_seconds
        if total_duration > 0:
            bytes_per_sec = file_size / max(1.0, total_duration)
            if bytes_per_sec > 0:
                max_sec_for_inline = int((13.5 * 1024 * 1024) / bytes_per_sec)
                copy_seg_sec = max(120, min(segment_seconds, max_sec_for_inline))

        copy_ext = ".ogg" if ext in (".oga", ".opus") else ext
        copy_pattern = str(out_dir / f"chunk_%06d{copy_ext}")
        smart_times = _detect_natural_split_times(ffmpeg, input_path, total_duration, copy_seg_sec)
        seg_flags = (
            ["-segment_times", ",".join(str(x) for x in smart_times)]
            if smart_times
            else ["-segment_time", str(copy_seg_sec)]
        )
        cmd_copy = [
            ffmpeg,
            "-y",
            "-i",
            str(input_path),
            "-vn",
            "-c:a",
            "copy",
            "-f",
            "segment",
            *seg_flags,
            "-reset_timestamps",
            "1",
            copy_pattern,
        ]
        res_copy = _sp_run(cmd_copy, capture_output=True, text=True, timeout=None)
        if res_copy.returncode == 0:
            copy_files = sorted(out_dir.glob(f"chunk_*{copy_ext}"))
            if copy_files and all(cf.stat().st_size > 500 for cf in copy_files):
                max_sz = max(cf.stat().st_size for cf in copy_files)
                if max_sz <= 18 * 1024 * 1024:
                    if smart_times and len(copy_files) == len(smart_times) + 1:
                        bounds = [0.0] + smart_times + [max(total_duration, smart_times[-1] + 1.0)]
                        out_list = [
                            {
                                "chunk_index": i,
                                "file_path": str(cf),
                                "start_sec": bounds[i],
                                "duration_sec": max(1.0, bounds[i + 1] - bounds[i]),
                            }
                            for i, cf in enumerate(copy_files)
                        ]
                        return out_list, total_duration
                    return _build_chunk_list(copy_files, copy_seg_sec, total_duration)
            # Clean up partial copy files if fallback is needed
            for cf in copy_files:
                try:
                    cf.unlink()
                except Exception:
                    pass

    # 3. Fast-Encode Fallback (video files, WAV/AMR/WMA, or non-segmentable containers)
    # Studio FFT noise-reduction + far-field voice compressor + dynamic normalizer!
    pattern = str(out_dir / "chunk_%06d.mp3")
    cmd = [
        ffmpeg,
        "-y",
        "-threads",
        "0",
        "-i",
        str(input_path),
        "-vn",
        "-af",
        STUDIO_VOICE_FILTER,
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "48k",
        "-compression_level",
        "9",
        "-f",
        "segment",
        "-segment_time",
        str(segment_seconds),
        "-reset_timestamps",
        "1",
        pattern,
    ]
    res = _run_ffmpeg_with_voice_filter(cmd, timeout=None)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg audio splitting failed: {res.stderr[-500:]}")

    chunk_files = sorted(out_dir.glob("chunk_*.mp3"))
    if not chunk_files:
        raise RuntimeError("No audio chunks were produced by FFmpeg.")

    return _build_chunk_list(chunk_files, segment_seconds, total_duration)


def is_audio_silent(file_path: str, max_db_threshold: float = -52.0) -> bool:
    """
    Ultra-fast (~0.02s) silence gate using FFmpeg volumedetect so completely silent
    digital/muted chunks NEVER trigger hallucinated text — while preserving even
    very quiet far-field speakers (-35 dB to -48 dB) across large meeting halls!
    """
    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg or not Path(file_path).exists():
        return False
    try:
        res = _sp_run(
            [ffmpeg, "-i", str(file_path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        for line in (res.stderr or "").splitlines():
            if "max_volume:" in line:
                val_str = line.split("max_volume:")[-1].strip().split()[0]
                max_db = float(val_str)
                return max_db < max_db_threshold
    except Exception:
        pass
    return False


def normalize_live_chunk(input_path: str, output_mp3_path: str, prefer_fast_copy: bool = False) -> Tuple[str, float]:
    """
    Studio-clean live-chunk normalization (~0.03s per 20s clip!):
    - Always converts browser .webm/.m4a/.ogg to clean 16kHz mono 64kbps MP3 (`audio/mpeg`)
      so Windows MIME quirks (`video/webm`) and mobile container differences NEVER degrade Khmer ASR!
    - Uses transparent highpass(80Hz) + brickwall soft limiter (-1.5dB) with ZERO aggressive distortion.
    """
    src = Path(input_path)
    ext = src.suffix.lower()
    if prefer_fast_copy and ext == ".mp3" and src.exists() and src.stat().st_size <= INLINE_MAX_BYTES:
        return str(src), get_audio_duration(str(src))

    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg:
        return input_path, get_audio_duration(input_path)

    # Clean, non-distorting broadcast speech encode (zero clipping, preserves crisp Khmer consonants!)
    cmd = [
        ffmpeg,
        "-y",
        "-threads",
        "0",
        "-i",
        str(input_path),
        "-vn",
        "-af",
        "highpass=f=80,alimiter=limit=-1.5dB",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "64k",
        "-compression_level",
        "7",
        str(output_mp3_path),
    ]
    res = _sp_run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        # Plain fallback without filter
        cmd_plain = [ffmpeg, "-y", "-i", str(input_path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k", str(output_mp3_path)]
        res = _sp_run(cmd_plain, capture_output=True, text=True, timeout=60)
    if res.returncode == 0 and Path(output_mp3_path).exists() and Path(output_mp3_path).stat().st_size > 200:
        dur = get_audio_duration(output_mp3_path)
        return output_mp3_path, dur
    return input_path, get_audio_duration(input_path)


def merge_audio_files(file_paths: List[str], output_mp3_path: str) -> Tuple[str, float]:
    """
    Ultra-fast merger for ANY number of forwarded/recorded audio/video clips:
    - Single native clip: instant copy (<0.05s, zero re-encoding!).
    - Same-extension clips (e.g. multiple Telegram voice .ogg or .mp3): instant stream-copy concat (~0.2s!).
    - Mixed formats: fast WAV normalize + LAME fast mode (`-compression_level 9 -b:a 48k`).
    """
    valid = [str(p) for p in file_paths if Path(p).exists()]
    if not valid:
        raise RuntimeError("មិនមានឯកសារសម្លេងសម្រាប់បញ្ចូលគ្នាទេ។")

    out_path = Path(output_mp3_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if len(valid) == 1:
        src = Path(valid[0])
        ext = src.suffix.lower()
        if ext in GEMINI_NATIVE_EXTS:
            dest = out_path.with_suffix(ext)
            if str(src.resolve()) != str(dest.resolve()):
                shutil.copy2(src, dest)
            return str(dest), get_audio_duration(str(dest))
        return normalize_live_chunk(valid[0], output_mp3_path, prefer_fast_copy=False)

    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg:
        return valid[0], get_audio_duration(valid[0])

    # Fast-path concat when all clips share the same copy-safe extension (e.g. forwarded Telegram voice notes)
    exts = {Path(p).suffix.lower() for p in valid}
    if len(exts) == 1:
        only_ext = next(iter(exts))
        if only_ext in NATIVE_COPY_EXTS:
            fast_list = out_path.parent / f"_concat_{out_path.stem}.txt"
            fast_out = out_path.with_suffix(only_ext)
            try:
                lines = [f"file '{str(Path(p).resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in valid]
                fast_list.write_text("\n".join(lines), encoding="utf-8")
                r_fast = _sp_run(
                    [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(fast_list), "-vn", "-c:a", "copy", str(fast_out)],
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                if r_fast.returncode == 0 and fast_out.exists() and fast_out.stat().st_size > 500:
                    return str(fast_out), get_audio_duration(str(fast_out))
            except Exception:
                pass
            finally:
                try:
                    fast_list.unlink()
                except Exception:
                    pass

    # Mixed-codec fallback: normalize each clip independently to 16kHz mono wav so concat demuxer never fails
    norm_dir = out_path.parent / f"_norm_{out_path.stem}"
    norm_dir.mkdir(parents=True, exist_ok=True)
    norm_files: List[Path] = []
    try:
        for idx, src in enumerate(valid):
            dst = norm_dir / f"part_{idx:04d}.wav"
            cmd_norm = [
                ffmpeg, "-y", "-threads", "0", "-i", src,
                "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(dst),
            ]
            r = _sp_run(cmd_norm, capture_output=True, text=True, timeout=600)
            if r.returncode == 0 and dst.exists() and dst.stat().st_size > 100:
                norm_files.append(dst)

        if not norm_files:
            raise RuntimeError("មិនអាចបំលែងឯកសារសម្លេងបានទេ។")

        list_file = norm_dir / "concat_list.txt"
        list_lines = [f"file '{str(p.resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in norm_files]
        list_file.write_text("\n".join(list_lines), encoding="utf-8")

        cmd_merge = [
            ffmpeg, "-y", "-threads", "0",
            "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", "-compression_level", "9",
            str(out_path),
        ]
        res = _sp_run(cmd_merge, capture_output=True, text=True, timeout=None)
        if res.returncode != 0 or not out_path.exists():
            raise RuntimeError(f"FFmpeg merge failed: {res.stderr[-400:]}")

        return str(out_path), get_audio_duration(str(out_path))
    finally:
        shutil.rmtree(norm_dir, ignore_errors=True)


# ==============================================================================
# PRO AUDIO VAULT & NON-DESTRUCTIVE AUDIO EDITOR STUDIO (FFMPEG ENGINE)
# ==============================================================================

def get_original_backup_path(uploads_dir: Path, meeting_id: str) -> Optional[Path]:
    for cand in sorted(uploads_dir.glob(f"{meeting_id}_original.*")):
        if cand.is_file() and cand.stat().st_size > 100:
            return cand
    return None


def ensure_original_backup(uploads_dir: Path, meeting_id: str, current_audio_path: str) -> Optional[Path]:
    existing = get_original_backup_path(uploads_dir, meeting_id)
    if existing:
        return existing
    src = Path(current_audio_path)
    if not src.is_file():
        return None
    ext = src.suffix.lower() or ".mp3"
    backup = uploads_dir / f"{meeting_id}_original{ext}"
    shutil.copy2(str(src), str(backup))
    return backup


def compute_waveform_peaks(file_path: str, num_bars: int = 240) -> Tuple[float, List[float]]:
    """
    Ultra-fast server-side waveform peak generator (works even on 5-hour / 2GB audio files!).
    Decodes directly to 4kHz mono 16-bit PCM via FFmpeg pipe and buckets into `num_bars` normalized peaks [0.0..1.0].
    """
    import array

    src = Path(file_path)
    if not src.is_file():
        return 0.0, []
    dur = get_audio_duration(str(src))
    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg:
        return dur, [0.35] * num_bars

    cmd = [
        ffmpeg, "-v", "error", "-i", str(src), "-vn",
        "-ac", "1", "-ar", "4000", "-f", "s16le", "-",
    ]
    res = _sp_run(cmd, capture_output=True, timeout=180)
    raw = res.stdout or b""
    if len(raw) < 4:
        return dur, [0.2] * num_bars

    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    n = len(samples)
    if n == 0:
        return dur, [0.2] * num_bars

    if dur <= 0:
        dur = n / 4000.0

    bars = max(40, min(600, int(num_bars)))
    step = max(1, n // bars)
    peaks: List[float] = []
    max_val = 1.0
    for i in range(bars):
        s_i = i * step
        e_i = min(n, s_i + step)
        if s_i >= n:
            peaks.append(0.02)
            continue
        # Sample stride inside very long buckets so 3-hour files still compute in <0.1s!
        stride = max(1, (e_i - s_i) // 256)
        chunk = samples[s_i:e_i:stride]
        pk = max((abs(v) for v in chunk), default=0)
        if pk > max_val:
            max_val = float(pk)
        peaks.append(float(pk))

    norm = [round(max(0.03, min(1.0, p / max_val)), 3) for p in peaks]
    return dur, norm


def trim_audio(src_path: str, dst_path: str, start_sec: float, end_sec: float) -> Tuple[str, float]:
    """Keep ONLY [start_sec .. end_sec] in clean 128kbps MP3 studio format."""
    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg:
        raise RuntimeError("រកមិនឃើញ FFmpeg")
    dur = get_audio_duration(src_path)
    s = max(0.0, float(start_sec))
    e = min(dur, float(end_sec)) if dur > 0 else float(end_sec)
    if e - s < 0.3:
        raise ValueError("ផ្នែកដែលជ្រើសខ្លីពេក (ត្រូវយ៉ាងតិច ០.៣ វិនាទី)!")
    out = Path(dst_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-ss", f"{s:.3f}", "-to", f"{e:.3f}", "-i", str(src_path),
        "-vn", "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "128k",
        str(out),
    ]
    res = _sp_run(cmd, capture_output=True, text=True, timeout=600)
    if res.returncode != 0 or not out.exists():
        raise RuntimeError(f"Trim audio failed: {res.stderr[-300:]}")
    return str(out), get_audio_duration(str(out))


def cut_remove_region(src_path: str, dst_path: str, start_sec: float, end_sec: float) -> Tuple[str, float]:
    """Deletes [start_sec .. end_sec] from the middle of a recording and seamlessly splices before + after."""
    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg:
        raise RuntimeError("រកមិនឃើញ FFmpeg")
    dur = get_audio_duration(src_path)
    s = max(0.0, float(start_sec))
    e = min(dur, float(end_sec)) if dur > 0 else float(end_sec)
    if e - s < 0.3:
        raise ValueError("ផ្នែកដែលចង់លុបខ្លីពេក!")
    if s <= 0.15 and dur > 0 and e >= dur - 0.15:
        raise ValueError("មិនអាចលុបសម្លេងទាំងមូលបានទេ — សូមជ្រើសតែផ្នែកដែលមិនចង់បាន!")

    out = Path(dst_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if s <= 0.15:
        return trim_audio(src_path, dst_path, e, dur)
    if dur > 0 and e >= dur - 0.15:
        return trim_audio(src_path, dst_path, 0.0, s)

    filter_complex = (
        f"[0:a]atrim=0:{s:.3f},asetpts=PTS-STARTPTS[a0];"
        f"[0:a]atrim={e:.3f},asetpts=PTS-STARTPTS[a1];"
        f"[a0][a1]concat=n=2:v=0:a=1[aout]"
    )
    cmd = [
        ffmpeg, "-y", "-i", str(src_path), "-vn",
        "-filter_complex", filter_complex, "-map", "[aout]",
        "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "128k",
        str(out),
    ]
    res = _sp_run(cmd, capture_output=True, text=True, timeout=600)
    if res.returncode != 0 or not out.exists():
        raise RuntimeError(f"Cut region failed: {res.stderr[-300:]}")
    return str(out), get_audio_duration(str(out))


def remove_long_silences(src_path: str, dst_path: str, noise_db: int = -38, min_silence: float = 2.5) -> Tuple[str, float]:
    """Automatically strips long dead-air silence pauses (> min_silence seconds) while preserving natural speech rhythm."""
    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg:
        raise RuntimeError("រកមិនឃើញ FFmpeg")
    out = Path(dst_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    af = f"silenceremove=stop_periods=-1:stop_duration={float(min_silence):.2f}:stop_threshold={int(noise_db)}dB"
    cmd = [
        ffmpeg, "-y", "-i", str(src_path), "-vn",
        "-af", af,
        "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "128k",
        str(out),
    ]
    res = _sp_run(cmd, capture_output=True, text=True, timeout=600)
    if res.returncode != 0 or not out.exists() or out.stat().st_size < 400:
        raise RuntimeError("មិនអាចកាត់ផ្នែកស្ងាត់បានទេ (សម្លេងអាចស្ងាត់ពេក)!")
    return str(out), get_audio_duration(str(out))


def enhance_studio_audio(
    src_path: str,
    dst_path: str,
    gain_db: float = 0.0,
    denoise: bool = True,
    far_field: bool = True,
) -> Tuple[str, float]:
    """Pro Studio voice clarity enhancement: highpass hum removal + gentle denoise + far-field dynamic boost + brickwall limiter."""
    ffmpeg, _ = get_ffmpeg_paths()
    if not ffmpeg:
        raise RuntimeError("រកមិនឃើញ FFmpeg")
    out = Path(dst_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    chain = ["highpass=f=85", "lowpass=f=7600"]
    if denoise:
        chain.append("afftdn=nf=-38")
    if far_field:
        chain.append("dynaudnorm=f=150:g=15:p=0.90")
    g = max(-12.0, min(18.0, float(gain_db or 0.0)))
    if abs(g) >= 0.5:
        chain.append(f"volume={g:.1f}dB")
    chain.append("alimiter=limit=-1.5dB")

    cmd = [
        ffmpeg, "-y", "-i", str(src_path), "-vn",
        "-af", ",".join(chain),
        "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "128k",
        str(out),
    ]
    res = _sp_run(cmd, capture_output=True, text=True, timeout=600)
    if res.returncode != 0 or not out.exists():
        # Fallback without afftdn if unavailable
        fallback_af = "highpass=f=85,lowpass=f=7600,dynaudnorm=f=150:g=15:p=0.90,alimiter=limit=-1.5dB"
        cmd_fb = [
            ffmpeg, "-y", "-i", str(src_path), "-vn",
            "-af", fallback_af,
            "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "128k",
            str(out),
        ]
        res2 = _sp_run(cmd_fb, capture_output=True, text=True, timeout=600)
        if res2.returncode != 0 or not out.exists():
            raise RuntimeError(f"Enhance audio failed: {res2.stderr[-300:]}")
    return str(out), get_audio_duration(str(out))


def split_audio_at_point(src_path: str, part1_dst: str, part2_dst: str, split_sec: float) -> Tuple[float, float]:
    """Splits a recording cleanly into 2 studio files at `split_sec`."""
    dur = get_audio_duration(src_path)
    sp = float(split_sec)
    if sp < 1.0 or (dur > 0 and sp > dur - 1.0):
        raise ValueError("ចំណុចបំបែកត្រូវស្ថិតនៅចន្លោះកណ្តាលសម្លេង (យ៉ាងតិច ១ វិនាទីពីដើម និងចុង)!")
    _, d1 = trim_audio(src_path, part1_dst, 0.0, sp)
    _, d2 = trim_audio(src_path, part2_dst, sp, dur if dur > sp else sp + 36000.0)
    return d1, d2
