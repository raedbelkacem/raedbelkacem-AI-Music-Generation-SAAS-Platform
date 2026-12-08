"""
Lambda: music-architect-generate-cover
Calls the SDXL-Turbo `cover` endpoint on Modal (backend/modal_app.py) and
uploads the returned PNG to S3. The cover is optional: if this fails, the
state machine continues and the song is saved without a cover.

Env vars:
  MODAL_COVER_URL   URL of the `cover` endpoint printed by `modal deploy`
  MODAL_KEY         Modal proxy auth token id
  MODAL_SECRET      Modal proxy auth token secret
  S3_BUCKET_NAME
"""
import base64
import json
import os

import boto3
import urllib.request

MODAL_COVER_URL = os.environ.get("MODAL_COVER_URL", "")
MODAL_KEY = os.environ.get("MODAL_KEY", "")
MODAL_SECRET = os.environ.get("MODAL_SECRET", "")
S3_BUCKET_NAME = os.environ.get("S3_BUCKET_NAME", "music-architect-ai-bucket")


def build_cover_prompt(ace_step_tags: str, categories: list) -> str:
    categories_str = ", ".join(categories) if categories else "music"
    return (
        f"Album cover art for {categories_str} music. "
        f"Music style: {ace_step_tags}. "
        "Professional album artwork, high quality, artistic, vibrant colors, "
        "modern design, music album cover style, no text, no letters."
    )


def call_modal(url: str, body: dict, timeout: int) -> dict:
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
    print(f"[Cover] Event keys: {list(event.keys())}")
    if not MODAL_COVER_URL:
        raise RuntimeError("MODAL_COVER_URL is not set")

    ace_step_tags = event.get("ace_step_tags") or "pop music"
    categories = event.get("categories") or []
    song_id = event.get("song_id", "unknown")

    try:
        prompt = build_cover_prompt(ace_step_tags, categories)
        print(f"[Cover] song_id={song_id} prompt={prompt[:120]}")

        result = call_modal(MODAL_COVER_URL, {"prompt": prompt}, timeout=160)
        image = base64.b64decode(result["image_b64"])

        s3_key = f"covers/{song_id}.png"
        boto3.client("s3").put_object(
            Bucket=S3_BUCKET_NAME, Key=s3_key, Body=image, ContentType="image/png"
        )
        print(f"[Cover] Uploaded to s3://{S3_BUCKET_NAME}/{s3_key}")
        return {"statusCode": 200, "cover_s3_key": s3_key, "song_id": song_id}

    except Exception as e:
        # Re-raise so Step Functions sees the failure. The state machine
        # catches it and continues without a cover (cover is optional).
        print(f"[Cover] Error: {str(e)}")
        raise
