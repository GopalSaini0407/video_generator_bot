import edge_tts
import json
import os
import re
from edge_tts.submaker import SubMaker

def _clean_text(text: str):
    """Sirf alphanumeric aur spaces rakho."""
    return "".join(ch for ch in text if ch.isalnum() or ch.isspace())

async def generate_voiceover(text: str, voice: str, output_path: str):
    """Generate voiceover .mp3 and return timestamps."""
    communicate = edge_tts.Communicate(text, voice, boundary="WordBoundary")

    submaker = SubMaker()
    boundaries = []

    with open(output_path, "wb") as audio_file:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_file.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                boundaries.append({
                    "text": chunk["text"],
                    "offset": chunk["offset"],
                    "duration": chunk["duration"]
                })
                submaker.feed(chunk)

    srt_path = output_path.replace(".mp3", ".srt")
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(submaker.get_srt())

    return {
        "audio_path": output_path,
        "srt_path": srt_path,
        "boundaries": boundaries
    }

async def get_segment_timings(boundaries, scenes):
    """Proportional allocation by character count — reliable for all languages."""
    total_duration = 0.0
    if boundaries:
        last = boundaries[-1]
        total_duration = (last["offset"] + last["duration"]) / 10_000_000

    if total_duration <= 0:
        # Fallback: approximate 0.3 sec per word
        total_words = sum(len(s["narration_text"].split()) for s in scenes)
        total_duration = max(total_words * 0.3, 1.0)

    counts = []
    for scene in scenes:
        clean = _clean_text(scene["narration_text"])
        counts.append(max(len(clean), 1))

    total_chars = sum(counts)
    timings = []
    cursor = 0.0
    for scene, count in zip(scenes, counts):
        seg_duration = total_duration * (count / total_chars)
        start = cursor
        end = cursor + seg_duration
        timings.append({
            "scene_id": scene["scene_id"],
            "start": round(start, 3),
            "end": round(end, 3),
            "duration": round(seg_duration, 3)
        })
        cursor = end

    return timings