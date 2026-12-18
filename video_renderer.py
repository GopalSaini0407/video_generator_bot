import subprocess
import os

def get_resolution(format_type: str):
    if format_type == "Short Video":
        return 1080, 1920
    return 1920, 1080

def render_scene(media_path: str, media_type: str, duration: float,
                 output_path: str, width: int, height: int):
    duration = max(float(duration), 2.0)
    if media_type == "image":
        frames = int(duration * 30)
        vf = (
            f"scale={width*2}:{height*2}:force_original_aspect_ratio=increase,"
            f"crop={width*2}:{height*2},"
            f"zoompan=z='min(zoom+0.0005,1.15)':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps=30"
        )
        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", media_path,
            "-vf", vf, "-t", str(duration),
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-an", output_path
        ]
    else:
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps=30"
        )
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", media_path,
            "-vf", vf, "-t", str(duration),
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-an", output_path
        ]

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"render_scene failed: {res.stderr[-400:]}")

def concat_and_mux(scene_paths: list, audio_path: str, output_path: str, srt_path: str = None):
    """Concatenate scenes and mux with voiceover. Optional subtitle burn-in."""
    if not scene_paths:
        raise RuntimeError("No scenes to concatenate")

    concat_file = "concat_list.txt"
    with open(concat_file, "w", encoding="utf-8", newline="\n") as f:
        f.write("ffconcat version 1.0\n")
        for p in scene_paths:
            abs_path = os.path.abspath(p).replace("\\", "/")
            escaped = abs_path.replace("'", "'\\''")
            f.write(f"file '{escaped}'\n")

    # Subtitle filter (agar srt_path diya gaya hai)
    vf_subtitle = []
    if srt_path and os.path.exists(srt_path):
        srt_abs = os.path.abspath(srt_path).replace("\\", "/").replace(":", "\\:")
        vf_subtitle = [
            "-vf",
            f"subtitles='{srt_abs}':force_style='FontSize=18,PrimaryColour=&HFFFFFF&,OutlineColour=&H000000&'"
        ]

    cmd = [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", concat_file,
        "-i", audio_path,
        *vf_subtitle,
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", "-pix_fmt", "yuv420p",
        output_path
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"concat_and_mux failed: {res.stderr[-400:]}")
    os.remove(concat_file)