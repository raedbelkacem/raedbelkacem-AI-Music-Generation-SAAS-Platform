"""
Lambda: music-architect-generate-music
Calls the ACE-Step `music` endpoint on Modal (backend/modal_app.py) and
uploads the returned audio to S3.

Env vars:
  MODAL_MUSIC_URL   URL of the `music` endpoint printed by `modal deploy`
  MODAL_KEY         Modal proxy auth token id
  MODAL_SECRET      Modal proxy auth token secret
  S3_BUCKET_NAME
"""
import base64
import json
import os

import boto3
import urllib.request

MODAL_MUSIC_URL = os.environ.get("MODAL_MUSIC_URL", "")
MODAL_KEY = os.environ.get("MODAL_KEY", "")
MODAL_SECRET = os.environ.get("MODAL_SECRET", "")
S3_BUCKET_NAME = os.environ.get("S3_BUCKET_NAME", "music-architect-ai-bucket")

MAX_AUDIO_SECONDS = 60  # keep in sync with backend/modal_app.py and the frontend


def call_modal(url: str, body: dict, timeout: int) -> dict:
    """POST to a Modal endpoint. Requests over ~150 s get a 303 redirect to a
    result URL, which urllib follows automatically."""
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Modal-Key": MODAL_KEY,
            "Modal-Secret": MODAL_SECRET,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def lambda_handler(event, context):
    print(f"[Music] Event keys: {list(event.keys())}")
    if not MODAL_MUSIC_URL:
        raise RuntimeError("MODAL_MUSIC_URL is not set")

    # Qwen returns tags like "[Pop, 120 BPM, Piano]"; ACE-Step wants plain comma-separated tags.
    ace_step_tags = (event.get("ace_step_tags") or "").strip().strip("[]").strip() \
        or "pop music, catchy melody, upbeat"
    lyrics = event.get("lyrics") or ""
    song_params = event.get("song_params") or {}
    song_id = event.get("song_id", "unknown")

    seed = song_params.get("seed")
    body = {
        "prompt": ace_step_tags,
        "lyrics": lyrics,
        "audio_duration": min(float(song_params.get("audio_duration") or MAX_AUDIO_SECONDS), MAX_AUDIO_SECONDS),
        "infer_step": int(song_params.get("infer_step") or 60),
        "guidance_scale": float(song_params.get("guidance_scale") or 15),
        "seed": int(seed) if seed is not None else None,
    }
    print(f"[Music] song_id={song_id} tags={ace_step_tags[:80]} duration={body['audio_duration']}")

    try:
        result = call_modal(MODAL_MUSIC_URL, body, timeout=170)
        audio = base64.b64decode(result["audio_b64"])

        s3_key = f"audio/{song_id}.wav"
        boto3.client("s3").put_object(
            Bucket=S3_BUCKET_NAME, Key=s3_key, Body=audio, ContentType="audio/wav"
        )
        print(f"[Music] Uploaded {len(audio)} bytes to s3://{S3_BUCKET_NAME}/{s3_key}")
        return {"statusCode": 200, "s3_key": s3_key, "song_id": song_id}

    except Exception as e:
        # Re-raise so Step Functions marks the state as failed and its
        # Retry/Catch rules apply (returning a 500 body counts as success).
        print(f"[Music] Error: {str(e)}")
        raise
