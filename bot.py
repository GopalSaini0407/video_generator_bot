import os
from dotenv import load_dotenv

load_dotenv()

import re
import json
import asyncio
import subprocess
import shutil
import httpx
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
    params = {"format": "Long Video", "visual_style": "Auto", "voice": DEFAULT_VOICE}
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
        elif in_script:
            script_lines.append(line)
        else:
            script_lines.append(line)
    return "\n".join(script_lines).strip(), params


async def analyze_script(script: str, visual_style: str):
    prompt = f"""You are a stock-footage search expert.

Analyze the narration script (it may be in Hindi, English, or any language).
Break it into sentence-level scenes.

Visual Style constraint: {visual_style}

Rules for media_type:
- "Auto": choose best among "video", "image", "gif"
- "Video Only": all "video"
- "Image Only": all "image"
- "GIF Only": all "gif"
- "Video + Image": only "video" or "image"
- "Image + GIF": only "image" or "gif"

CRITICAL RULES FOR search_query and fallback_query:
1. ALWAYS write search_query and fallback_query in ENGLISH, even if the script is in Hindi or another language.
2. Translate the scene's visual meaning into English first, then pick 2 simple concrete nouns.
3. NO abstract words (no scary, haunted, mysterious, lonely, sad).
4. NO shot-type words (no close-up, wide, aerial, slow motion).
5. Format: "<noun1> <noun2>"
   Good: "wooden door", "old house", "dark hallway", "full moon", "broken mirror"
6. narration_text must stay in the ORIGINAL script language (do not translate it).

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
                    "scene_id": 1,
                    "narration_text": script,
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
    """Send preview and return message_id."""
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


async def prepare_preview(update: Update, script: str, params: dict):
    chat_id = update.message.chat_id
    msg = await update.message.reply_text("🧠 Analyzing script & detecting mood...")

    analysis = await analyze_script(script, params["visual_style"])
    scenes = analysis["scenes"]
    print("SCENES COUNT:", len(scenes))
    print("SCENES:", json.dumps(scenes, ensure_ascii=False))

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
    scene_data = []
    preview_msg_ids = []

    for i, scene in enumerate(scenes):
        duration = max(timings[i]["duration"], 2.0) if i < len(timings) else 2.5
        sid = scene["scene_id"]
        raw_video_path = str(work_dir / f"raw_{sid}.mp4")
        raw_image_path = str(work_dir / f"raw_{sid}.jpg")
        media_type = scene.get("media_type", "video")
        query = scene.get("search_query", "nature landscape")
        fallback_query = scene.get("fallback_query", query)

        print(f"Scene {sid}: type={media_type}, query={query}, dur={duration}")

        result = None
        if media_type == "video":
            result = await fetch_video(query, fallback_query, raw_video_path, exclude_urls=set())
        elif media_type == "image":
            result = await fetch_image(query, raw_image_path, exclude_urls=set())
        else:
            raw_gif_path = str(work_dir / f"raw_{sid}_gif.mp4")
            result = await fetch_gif(query, raw_gif_path, exclude_urls=set())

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

        used_urls = [result.get("url", "")]
        scene_data.append({
            "scene_id": sid,
            "narration_text": scene["narration_text"],
            "media_type": media_type,
            "actual_type": actual_type,
            "query": query,
            "fallback_query": fallback_query,
            "source": result.get("source", "unknown"),
            "raw_path": media_path,
            "duration": duration,
            "used_urls": used_urls,
        })

        mid = await _send_preview(update, result, sid, query, actual_type, media_path)
        preview_msg_ids.append(mid)

    preview_state[chat_id] = {
        "scenes": scene_data,
        "params": params,
        "audio_path": audio_path,
        "srt_path": tts_result["srt_path"],
        "work_dir": str(work_dir),
        "width": width,
        "height": height,
        "preview_msg_ids": preview_msg_ids,
    }

    tip = await update.message.reply_text(
        "👀 Preview bhej diya.\n"
        "✅ OK → video render\n"
        "🔄 NEW → naya media fetch\n"
        "❌ CANCEL → cancel + delete"
    )
    preview_state[chat_id]["preview_msg_ids"].append(tip.message_id)


async def render_from_preview(update: Update):
    chat_id = update.message.chat_id
    state = preview_state.get(chat_id)
    if not state:
        await update.message.reply_text("Koi pending preview nahi hai.")
        return

    msg = await update.message.reply_text("⚙️ Rendering final video...")
    work_dir = Path(state["work_dir"])
    width = state["width"]
    height = state["height"]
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

    # Delete preview messages
    for mid in state.get("preview_msg_ids", []):
        try:
            await update.message.chat.delete_message(mid)
        except Exception:
            pass

    preview_state.pop(chat_id, None)
    if work_dir.exists():
        shutil.rmtree(work_dir)
    await msg.delete()


async def refetch_preview(update: Update):
    chat_id = update.message.chat_id
    state = preview_state.get(chat_id)
    if not state:
        await update.message.reply_text("Koi pending preview nahi hai.")
        return

    work_dir = Path(state["work_dir"])

    # Delete old preview messages
    for mid in state.get("preview_msg_ids", []):
        try:
            await update.message.chat.delete_message(mid)
        except Exception:
            pass

    await update.message.reply_text("🔄 Naya media fetch kar raha hoon...")

    new_scene_data = []
    new_preview_msg_ids = []

    for sc in state["scenes"]:
        sid = sc["scene_id"]
        media_type = sc["media_type"]
        query = sc["query"]
        fallback_query = sc.get("fallback_query", query)
        duration = sc["duration"]
        raw_video_path = str(work_dir / f"raw_{sid}.mp4")
        raw_image_path = str(work_dir / f"raw_{sid}.jpg")

        if os.path.exists(sc["raw_path"]):
            try:
                os.remove(sc["raw_path"])
            except Exception:
                pass

        # exclude old urls
        exclude = set(sc.get("used_urls", []))
        result = None
        if media_type == "video":
            result = await fetch_video(query, fallback_query, raw_video_path, exclude_urls=exclude)
        elif media_type == "image":
            result = await fetch_image(query, raw_image_path, exclude_urls=exclude)
        else:
            raw_gif_path = str(work_dir / f"raw_{sid}_gif.mp4")
            result = await fetch_gif(query, raw_gif_path, exclude_urls=exclude)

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

        used_urls = sc.get("used_urls", []) + [result.get("url", "")]
        new_scene_data.append({
            "scene_id": sid,
            "narration_text": sc["narration_text"],
            "media_type": media_type,
            "actual_type": actual_type,
            "query": query,
            "fallback_query": fallback_query,
            "source": result.get("source", "unknown"),
            "raw_path": media_path,
            "duration": duration,
            "used_urls": used_urls,
        })

        mid = await _send_preview(update, result, sid, query, actual_type, media_path)
        new_preview_msg_ids.append(mid)

    tip = await update.message.reply_text("👀 Naya preview bhej diya. OK / NEW / CANCEL bhejo.")
    new_preview_msg_ids.append(tip.message_id)

    state["scenes"] = new_scene_data
    state["preview_msg_ids"] = new_preview_msg_ids
    preview_state[chat_id] = state


async def cancel_preview(update: Update):
    chat_id = update.message.chat_id
    state = preview_state.pop(chat_id, None)
    if state:
        for mid in state.get("preview_msg_ids", []):
            try:
                await update.message.chat.delete_message(mid)
            except Exception:
                pass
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
        elif upper == "NEW":
            await refetch_preview(update)
            return
        elif upper == "CANCEL":
            await cancel_preview(update)
            return
        else:
            await update.message.reply_text("Preview pending hai. OK / NEW / CANCEL bhejo.")
            return

    script, params = parse_user_message(text)
    if not script:
        await update.message.reply_text("Script khali hai. Format: Script: ...")
        return
    try:
        await prepare_preview(update, script, params)
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")


def main():
    app = Application.builder().token(os.getenv("TELEGRAM_BOT_TOKEN")).build()
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    print("Bot chalu hai...")
    app.run_polling()


if __name__ == "__main__":
    main()