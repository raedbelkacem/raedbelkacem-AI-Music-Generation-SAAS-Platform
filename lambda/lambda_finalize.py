import json
import os
import boto3
from datetime import datetime

# Environment variables
S3_BUCKET_NAME = os.environ.get("S3_BUCKET_NAME", "music-architect-ai-bucket")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
PRESIGNED_URL_EXPIRY = 3600  # 1 hour


def generate_presigned_url(s3_key: str) -> str:
    """Generate a presigned URL for an S3 object."""
    s3_client = boto3.client("s3", region_name=AWS_REGION)
    url = s3_client.generate_presigned_url(
        "get_object",
        Params={"Bucket": S3_BUCKET_NAME, "Key": s3_key},
        ExpiresIn=PRESIGNED_URL_EXPIRY
    )
    return url


def save_metadata(song_id: str, metadata: dict) -> None:
    """Save generation metadata to S3."""
    s3_client = boto3.client("s3", region_name=AWS_REGION)
    s3_key = f"metadata/{song_id}.json"

    s3_client.put_object(
        Bucket=S3_BUCKET_NAME,
        Key=s3_key,
        Body=json.dumps(metadata, indent=2, default=str).encode("utf-8"),
        ContentType="application/json"
    )
    print(f"[Lambda3] Metadata saved to s3://{S3_BUCKET_NAME}/{s3_key}")


def lambda_handler(event, context):
    """
    Lambda 3: Finalize
    Input: {
        song_id,
        music_result: { s3_key, song_id },
        cover_result: { cover_s3_key, song_id },
        ace_step_tags,
        lyrics,
        categories,
        generation_type
    }
    Output: {
        s3_key,
        cover_image_s3_key,
        audio_url,
        cover_url,
        categories,
        song_id
    }
    """
    try:
        song_id = event.get("song_id", "unknown")
        music_result = event.get("music_result", {})
        cover_result = event.get("cover_result", {})
        ace_step_tags = event.get("ace_step_tags", "")
        lyrics = event.get("lyrics", "")
        categories = event.get("categories", [])
        generation_type = event.get("generation_type", "")

        print(f"[Lambda3] Finalizing song_id: {song_id}")
        print(f"[Lambda3] Music result: {music_result}")
        print(f"[Lambda3] Cover result: {cover_result}")

        # Get S3 keys
        s3_key = music_result.get("s3_key", "")
        cover_s3_key = cover_result.get("cover_s3_key", "")

        # Audio is mandatory: without it the song must be marked failed.
        if not s3_key:
            raise ValueError(f"No audio s3_key in music_result for song {song_id}")

        # Generate presigned URLs
        audio_url = generate_presigned_url(s3_key) if s3_key else ""
        cover_url = generate_presigned_url(cover_s3_key) if cover_s3_key else ""

        print(f"[Lambda3] Audio URL generated: {bool(audio_url)}")
        print(f"[Lambda3] Cover URL generated: {bool(cover_url)}")

        # Save metadata
        metadata = {
            "song_id": song_id,
            "s3_key": s3_key,
            "cover_image_s3_key": cover_s3_key,
            "ace_step_tags": ace_step_tags,
            "lyrics": lyrics,
            "categories": categories,
            "generation_type": generation_type,
            "created_at": datetime.utcnow().isoformat(),
            "status": "completed"
        }
        save_metadata(song_id, metadata)

        return {
            "statusCode": 200,
            "song_id": song_id,
            "s3_key": s3_key,
            "cover_image_s3_key": cover_s3_key,
            "audio_url": audio_url,
            "cover_url": cover_url,
            "categories": categories,
            "status": "completed"
        }

    except Exception as e:
        # Re-raise so the execution ends FAILED and the poller marks the song failed.
        print(f"[Lambda3] Error: {str(e)}")
        raise
