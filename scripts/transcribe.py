"""Transcribe videos using mlx-whisper with word-level timestamps."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

# mlx-whisper is imported lazily — it's heavy


def extract_audio(video_path: str, audio_path: str) -> bool:
    """Extract audio from video using ffmpeg. 16kHz mono WAV for Whisper."""
    cmd = [
        "ffmpeg", "-i", video_path,
        "-vn",                   # no video
        "-acodec", "pcm_s16le",  # 16-bit PCM
        "-ar", "16000",          # 16kHz sample rate
        "-ac", "1",              # mono
        "-y",                    # overwrite
        audio_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    return result.returncode == 0 and os.path.exists(audio_path)


def format_timestamp(seconds: float) -> str:
    """Convert seconds to [MM:SS] or [HH:MM:SS] format."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def transcribe_video(
    video_path: str,
    model: str = "mlx-community/whisper-large-v3-mlx",
    language: str = "zh",
) -> dict | None:
    """Transcribe a single video. Returns dict with segments, full_text, duration."""
    import mlx_whisper

    video_path = str(video_path)
    audio_path = video_path.rsplit(".", 1)[0] + "_audio.wav"

    # Extract audio
    if not os.path.exists(audio_path):
        if not extract_audio(video_path, audio_path):
            print(f"   ⚠️ 音频提取失败: {video_path}")
            return None

    # Transcribe with mlx-whisper
    print(f"   🎙️ 转录中: {os.path.basename(video_path)}")
    t0 = time.time()

    try:
        result = mlx_whisper.transcribe(
            audio_path,
            path_or_hf_repo=model,
            word_timestamps=True,
            language=language,
            temperature=(0.0,),
            condition_on_previous_text=True,
        )
    except Exception as e:
        print(f"   ⚠️ 转录失败: {e}")
        return None

    elapsed = time.time() - t0
    duration = result.get("segments", [{}])[-1].get("end", 0) if result.get("segments") else 0
    realtime = elapsed / duration if duration > 0 else 0
    print(f"   ✅ 完成 ({elapsed:.0f}s, {realtime:.1f}x 实时)")

    # Build segment list with timestamps
    segments = []
    for seg in result.get("segments", []):
        text = seg.get("text", "").strip()
        if not text:
            continue
        entry = {
            "start": seg["start"],
            "end": seg["end"],
            "text": text,
        }
        # Add word-level timestamps if available
        words = seg.get("words", [])
        if words:
            entry["words"] = [
                {"word": w["word"], "start": w["start"], "end": w["end"]}
                for w in words
            ]
        segments.append(entry)

    # Clean up audio
    try:
        os.remove(audio_path)
    except OSError:
        pass

    return {
        "segments": segments,
        "full_text": result.get("text", "").strip(),
        "duration": duration,
        "language": result.get("language", language),
        "model": model,
    }


def transcribe_blogger(
    video_dir: str,
    model: str = "mlx-community/whisper-large-v3-mlx",
    language: str = "zh",
) -> dict:
    """Transcribe all untranscribed videos in a directory.

    Returns: {video_filename: transcript_dict}
    """
    video_dir = Path(video_dir)
    transcripts = {}

    # Find videos that don't have transcripts yet
    video_exts = {".mp4", ".mkv", ".webm", ".mov", ".flv"}
    for video_file in sorted(video_dir.iterdir()):
        if video_file.suffix not in video_exts:
            continue

        # Check if transcript already exists
        json_path = video_file.with_suffix(".transcript.json")
        if json_path.exists():
            try:
                existing = json.loads(json_path.read_text())
                transcripts[video_file.name] = existing
                continue
            except json.JSONDecodeError:
                pass

        # Transcribe
        result = transcribe_video(str(video_file), model, language)
        if result:
            transcripts[video_file.name] = result
            # Save JSON cache
            json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            transcripts[video_file.name] = None

    return transcripts


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("video_dir")
    ap.add_argument("--model", default="mlx-community/whisper-large-v3")
    args = ap.parse_args()

    results = transcribe_blogger(args.video_dir, args.model)
    print(f"\n转录完成: {len(results)} 个文件")
    for fn, t in results.items():
        if t:
            dur = t.get("duration", 0)
            print(f"  {fn}: {format_timestamp(dur)} ({len(t['segments'])} 段)")
