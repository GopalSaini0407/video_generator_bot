import os
from dotenv import load_dotenv

load_dotenv()

import re
import json
import asyncio
import subprocess
import shutil
import threading
import httpx
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from telegram import Update
from telegram.ext import Application, MessageHandler, filters, ContextTypes
from google import genai
from google.genai import errors

from tts_engine import generate_voiceover, get_segment_timings
from media_fetcher import fetch_video, fetch_image, fetch_gif
from video_renderer import get_resolution, render_scene, concat_and_mux

GEMINI_KEY = os.getenv("GEMINI_API_KEY")
DEFAULT_VOICE = os.getenv("DEFAULT_VOICE", "hi-IN-MadhurNeural")
client = genai.Client(api_key=GEMINI_KEY)

preview_state = {}


def parse_user_message(text: str):
    lines = text.strip().split("\n")
    script_lines = []
    params = {"format": "Long Video", "visual_style": "Auto", "voice": DEFAULT_VOICE, "doc_type": "Normal"}
    in_script = False
    for line in lines:
        if line.startswith("Script:"):
            in_script = True
            script_lines.append(line.replace("Script:", "").strip())
        elif line.startswith("Format:"):
            in_script = False
            params["format"] = line.replace("Format:", "").strip()
        elif line.startswith("Visual Style:"):
            in_script = False
            params["visual_style"] = line.replace("Visual Style:", "").strip()
        elif line.startswith("Voice:"):
            in_script = False
            params["voice"] = line.replace("Voice:", "").strip()
        elif line.startswith("Type:"):
            in_script = False
            val = line.replace("Type:", "").strip()
            params["doc_type"] = "Documentary" if val.lower().startswith("doc") else "Normal"
        elif in_script:
            script_lines.append(line)
        else:
            script_lines.append(line)
    return "\n".join(script_lines).strip(), params


async def analyze_script(script: str, visual_style: str, doc_type: str):
    prompt = f"""You are a stock-footage search expert.

Analyze the narration script (it may be in Hindi, English, or any language).
Break it into sentence-level scenes.

Visual Style constraint: {visual_style}
Script Type: {doc_type} (Documentary or Normal)

Rules for media_type:
- "Auto": choose best among "video", "image", "gif"
- "Video Only": all "video"
- "Image Only": all "image"
- "GIF Only": all "gif"
- "Video + Image": only "video" or "image"
- "Image + GIF": only "image" or "gif"

CRITICAL RULES FOR search_query and fallback_query:
1. ALWAYS write search_query and fallback_query in ENGLISH, even if the script is in Hindi or another language.
2. If Script Type is Documentary and the script is about a famous person, ALWAYS put their FULL NAME (English spelling) as the FIRST TWO WORDS of search_query (e.g., "MS Dhoni", "Virat Kohli", "Lionel Messi"). Do NOT add extra words before the name.
3. Translate the scene's visual meaning into English first, then pick 2 simple concrete nouns.
4. NO abstract words (no scary, haunted, mysterious, lonely, sad).
5. NO shot-type words (no close-up, wide, aerial, slow motion).
6. Format: "<noun1> <noun2>"
7. narration_text must stay in the ORIGINAL script language (do not translate it).

IMPORTANT: Include ALL sentences from the script. Do not skip any.

Return strict JSON:
{{
  "detected_genre": "...",
  "mood_keywords": ["..."],
  "scenes": [
    {{"scene_id": 1, "narration_text": "...", "media_type": "video", "search_query": "...", "fallback_query": "..."}}
  ]
}}

Script:
{script}"""

    max_retries = 5
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config={"response_mime_type": "application/json"}
            )
            data = json.loads(response.text)
            if not data.get("scenes"):
                data["scenes"] = [{
                    "scene_id": 1, "narration_text": script,
                    "media_type": "video",
                    "search_query": "nature landscape",
                    "fallback_query": "sky clouds"
                }]
            return data
        except errors.ServerError as e:
            if attempt < max_retries - 1:
                wait_time = 2 ** attempt
                print(f"Gemini busy (503). Retry in {wait_time}s...")
                await asyncio.sleep(wait_time)
            else:
                raise e
        except Exception as e:
            raise e


async def _send_preview(update, result, sid, query, actual_type, media_path):
    caption = f"Scene {sid} | {query}\nSource: {result.get('source', 'unknown')}\nType: {actual_type}"
    try:
        if actual_type == "image":
            with open(media_path, "rb") as f:
                m = await update.message.reply_photo(photo=f, caption=caption)
        else:
            with open(media_path, "rb") as f:
                m = await update.message.reply_video(video=f, caption=caption)
        return m.message_id
    except Exception as e:
        m = await update.message.reply_text(f"Scene {sid} preview failed: {e}")
        return m.message_id


async def _delete_messages(update, message_ids):
    for mid in message_ids:
        try:
            await update.message.chat.delete_message(mid)
        except Exception:
            pass


async def _fetch_media_for_scene(scene, work_dir, exclude_urls, documentary=False):
    sid = scene["scene_id"]
    media_type = scene.get("media_type", "video")
    query = scene.get("search_query", "nature landscape")
    fallback_query = scene.get("fallback_query", query)
    raw_video_path = str(work_dir / f"raw_{sid}.mp4")
    raw_image_path = str(work_dir / f"raw_{sid}.jpg")
    raw_gif_path = str(work_dir / f"raw_{sid}_gif.mp4")
    if media_type == "video":
        result = await fetch_video(query, fallback_query, raw_video_path, exclude_urls=exclude_urls, documentary=documentary)
    elif media_type == "image":
        result = await fetch_image(query, raw_image_path, exclude_urls=exclude_urls, documentary=documentary)
    else:
        result = await fetch_gif(query, raw_gif_path, exclude_urls=exclude_urls)
    if not result:
        fallback_img = str(work_dir / f"fallback_{sid}.jpg")
        async with httpx.AsyncClient(timeout=30) as cl:
            rr = await cl.get("https://picsum.photos/1920/1080", follow_redirects=True)
            with open(fallback_img, "wb") as f:
                f.write(rr.content)
        result = {"type": "image", "path": fallback_img, "source": "picsum", "url": "picsum"}
    media_path = result["path"]
    actual_type = result.get("type", media_type if media_type != "gif" else "video")
    if media_type == "image":
        actual_type = "image"
    elif media_type == "gif":
        actual_type = "video"
    return result, actual_type


async def prepare_preview(update: Update, script: str, params: dict):
    chat_id = update.message.chat_id
    msg = await update.message.reply_text("🧠 Analyzing script & detecting mood...")
    analysis = await analyze_script(script, params["visual_style"], params["doc_type"])
    scenes = analysis["scenes"]

    vs = params["visual_style"].lower().strip()
    if vs == "image only":
        for sc in scenes:
            sc["media_type"] = "image"
    elif vs == "video only":
        for sc in scenes:
            sc["media_type"] = "video"
    elif vs == "gif only":
        for sc in scenes:
            sc["media_type"] = "gif"
    elif vs == "video + image":
        for sc in scenes:
            if sc.get("media_type") not in ("video", "image"):
                sc["media_type"] = "image"
    elif vs == "image + gif":
        for sc in scenes:
            if sc.get("media_type") not in ("image", "gif"):
                sc["media_type"] = "image"

    print("SCENES COUNT:", len(scenes))
    print("SCENES:", json.dumps(scenes, ensure_ascii=False))
    print("DOC_TYPE:", params["doc_type"], "| VISUAL_STYLE:", params["visual_style"])

    await msg.edit_text("🎙️ Generating voiceover & timestamps...")
    work_dir = Path(f"work_{chat_id}")
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(exist_ok=True)
    audio_path = str(work_dir / "voiceover.mp3")
    tts_result = await generate_voiceover(script, params["voice"], audio_path)
    timings = await get_segment_timings(tts_result["boundaries"], scenes)
    print("TIMINGS:", timings)

    await msg.edit_text("🎬 Fetching stock media for preview...")
    width, height = get_resolution(params["format"])
    is_doc = params["doc_type"] == "Documentary"
    scene_data = []
    scene_msg_ids = {}

    for i, scene in enumerate(scenes):
        duration = max(timings[i]["duration"], 2.0) if i < len(timings) else 2.5
        sid = scene["scene_id"]
        print(f"Scene {sid}: type={scene.get('media_type')}, query={scene.get('search_query')}, doc={is_doc}")
        result, actual_type = await _fetch_media_for_scene(scene, work_dir, set(), documentary=is_doc)
        media_path = result["path"]
        used_urls = [result.get("url", "")]
        scene_data.append({
            "scene_id": sid, "narration_text": scene["narration_text"],
            "media_type": scene.get("media_type", "video"),
            "actual_type": actual_type, "query": scene.get("search_query", ""),
            "fallback_query": scene.get("fallback_query", ""),
            "source": result.get("source", "unknown"),
            "raw_path": media_path, "duration": duration, "used_urls": used_urls,
        })
        mid = await _send_preview(update, result, sid, scene.get("search_query", ""), actual_type, media_path)
        scene_msg_ids[sid] = mid

    tip = await update.message.reply_text(
        "👀 Preview bhej diya.\n"
        "✅ OK → final video render\n"
        "🔄 R<number> → us scene ka naya media (jaise R2, R5)\n"
        "❌ CANCEL → cancel + delete all"
    )

    preview_state[chat_id] = {
        "scenes": scene_data, "params": params,
        "audio_path": audio_path, "srt_path": tts_result["srt_path"],
        "work_dir": str(work_dir), "width": width, "height": height,
        "preview_msg_ids": [tip.message_id], "scene_msg_ids": scene_msg_ids,
    }


async def render_from_preview(update: Update):
    chat_id = update.message.chat_id
    state = preview_state.get(chat_id)
    if not state:
        await update.message.reply_text("Koi pending preview nahi hai.")
        return
    all_ids = list(state.get("preview_msg_ids", [])) + list(state.get("scene_msg_ids", {}).values())
    await _delete_messages(update, all_ids)
    msg = await update.message.reply_text("⚙️ Rendering final video...")
    work_dir = Path(state["work_dir"])
    width, height = state["width"], state["height"]
    scene_paths = []
    for sc in state["scenes"]:
        sid = sc["scene_id"]
        scene_path = str(work_dir / f"scene_{sid}.mp4")
        render_scene(sc["raw_path"], sc["actual_type"], sc["duration"], scene_path, width, height)
        if os.path.exists(scene_path):
            scene_paths.append(scene_path)
    final_path = str(work_dir / "final.mp4")
    concat_and_mux(scene_paths, state["audio_path"], final_path, srt_path=state["srt_path"])
    await msg.edit_text("📤 Uploading video...")
    with open(final_path, "rb") as f:
        await update.message.reply_video(video=f, caption="✅ Video ready!")
    preview_state.pop(chat_id, None)
    if work_dir.exists():
        shutil.rmtree(work_dir)
    await msg.delete()


async def reject_scene(update: Update, sid: int):
    chat_id = update.message.chat_id
    state = preview_state.get(chat_id)
    if not state:
        await update.message.reply_text("Koi pending preview nahi hai.")
        return
    target = None
    for sc in state["scenes"]:
        if sc["scene_id"] == sid:
            target = sc
            break
    if not target:
        await update.message.reply_text(f"Scene {sid} nahi mila.")
        return
    old_mid = state["scene_msg_ids"].get(sid)
    if old_mid:
        await _delete_messages(update, [old_mid])
    if os.path.exists(target["raw_path"]):
        try:
            os.remove(target["raw_path"])
        except Exception:
            pass
    work_dir = Path(state["work_dir"])
    exclude = set(target.get("used_urls", []))
    query = target.get("query", "")
    fallback_query = target.get("fallback_query", query)
    media_type = target.get("media_type", "video")
    is_doc = state["params"]["doc_type"] == "Documentary"
    scene_spec = {
        "scene_id": sid, "narration_text": target["narration_text"],
        "media_type": media_type, "search_query": query, "fallback_query": fallback_query,
    }
    result, actual_type = await _fetch_media_for_scene(scene_spec, work_dir, exclude, documentary=is_doc)
    media_path = result["path"]
    target["raw_path"] = media_path
    target["actual_type"] = actual_type
    target["source"] = result.get("source", "unknown")
    target["used_urls"] = target.get("used_urls", []) + [result.get("url", "")]
    new_mid = await _send_preview(update, result, sid, query, actual_type, media_path)
    state["scene_msg_ids"][sid] = new_mid
    preview_state[chat_id] = state
    await update.message.reply_text(f"🔄 Scene {sid} ka naya preview bhej diya.")


async def cancel_preview(update: Update):
    chat_id = update.message.chat_id
    state = preview_state.pop(chat_id, None)
    if state:
        all_ids = list(state.get("preview_msg_ids", [])) + list(state.get("scene_msg_ids", {}).values())
        await _delete_messages(update, all_ids)
        work_dir = Path(state["work_dir"])
        if work_dir.exists():
            shutil.rmtree(work_dir)
    await update.message.reply_text("❌ Cancelled. Temp files deleted.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    text = update.message.text.strip()
    if chat_id in preview_state:
        upper = text.upper()
        if upper == "OK":
            await render_from_preview(update)
            return
        elif upper == "CANCEL":
            await cancel_preview(update)
            return
        elif upper.startswith("R") and upper[1:].isdigit():
            sid = int(upper[1:])
            await reject_scene(update, sid)
            return
        else:
            await update.message.reply_text(
                "Preview pending hai.\nOK → render\nR<number> → us scene ka naya media (jaise R2, R5)\nCANCEL → cancel"
            )
            return
    script, params = parse_user_message(text)
    if not script:
        await update.message.reply_text("Script khali hai. Format: Script: ...")
        return
    try:
        await prepare_preview(update, script, params)
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, format, *args):
        pass


def run_health_server():
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()


def main():
    threading.Thread(target=run_health_server, daemon=True).start()
    app = Application.builder().token(os.getenv("TELEGRAM_BOT_TOKEN")).build()
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    print("Bot chalu hai...")
    app.run_polling()


if __name__ == "__main__":
    main()