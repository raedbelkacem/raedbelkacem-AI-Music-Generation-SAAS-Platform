from dotenv import load_dotenv
load_dotenv()

import hmac
import json
import os
import re
import uuid
from typing import Optional

import boto3
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

# ─────────────────────────────────────────────
# Config (all from env — see backend/.env.example)
# ─────────────────────────────────────────────
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
STEP_FUNCTIONS_ARN = os.environ.get("STEP_FUNCTIONS_ARN", "")
API_KEY = os.environ.get("API_KEY", "")
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000").split(",")
    if o.strip()
]

if not STEP_FUNCTIONS_ARN:
    raise RuntimeError("STEP_FUNCTIONS_ARN is not set")
if len(API_KEY) < 16:
    raise RuntimeError("API_KEY is not set (or shorter than 16 characters)")

# arn:aws:states:<region>:<account>:stateMachine:<name>
#   -> arn:aws:states:<region>:<account>:execution:<name>:
EXECUTION_ARN_PREFIX = STEP_FUNCTIONS_ARN.replace(":stateMachine:", ":execution:", 1) + ":"

# Step Functions execution names: 1-80 chars of letters, digits, - and _
EXECUTION_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

app = FastAPI(title="Music Architect AI")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-API-Key"],
)

sf_client = boto3.client("stepfunctions", region_name=AWS_REGION)


def require_api_key(x_api_key: str = Header(default="")) -> None:
    if not hmac.compare_digest(x_api_key, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid API key")


class GenerateRequest(BaseModel):
    # Database id of the song; used as the execution name so S3 keys and
    # metadata line up with the DB row and duplicate submits are rejected.
    song_id: Optional[str] = None
    guidance_scale: float = Field(default=7.5, ge=1, le=30)
    # Must match the cap in lambda/lambda_generate_music.py
    audio_duration: float = Field(default=60.0, gt=0, le=60)
    infer_step: int = Field(default=60, ge=1, le=200)
    seed: Optional[int] = None
    instrumental: Optional[bool] = False
    full_described_song: Optional[str] = None
    prompt: Optional[str] = None
    lyrics: Optional[str] = None
    described_lyrics: Optional[str] = None


def get_generation_type(request: GenerateRequest) -> str:
    if request.full_described_song:
        return "from_description"
    if request.lyrics and request.prompt:
        return "with_lyrics"
    if request.described_lyrics and request.prompt:
        return "with_described_lyrics"
    raise HTTPException(status_code=422, detail="Missing required generation fields")


def build_user_input(request: GenerateRequest) -> dict:
    return {
        "full_described_song": request.full_described_song or "",
        "prompt": request.prompt or "",
        "lyrics": request.lyrics or "",
        "described_lyrics": request.described_lyrics or "",
        "instrumental": request.instrumental or False,
    }


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/generate-async", dependencies=[Depends(require_api_key)])
async def generate_async(request: GenerateRequest):
    song_id = request.song_id or str(uuid.uuid4())
    if not EXECUTION_NAME_RE.match(song_id):
        raise HTTPException(status_code=422, detail="Invalid song_id")

    generation_type = get_generation_type(request)

    payload = {
        "song_id": song_id,
        "generation_type": generation_type,
        "user_input": build_user_input(request),
        "song_params": {
            "guidance_scale": request.guidance_scale,
            "audio_duration": request.audio_duration,
            "infer_step": request.infer_step,
            "seed": request.seed,
            "instrumental": request.instrumental,
        },
    }

    try:
        response = sf_client.start_execution(
            stateMachineArn=STEP_FUNCTIONS_ARN,
            name=song_id,
            input=json.dumps(payload),
        )
    except sf_client.exceptions.ExecutionAlreadyExists:
        raise HTTPException(status_code=409, detail="Generation already started for this song")
    except Exception as e:
        print(f"[generate-async] start_execution failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to start execution")

    return {
        "execution_arn": response["executionArn"],
        "song_id": song_id,
        "status": "processing",
        "message": "Generation started",
    }


@app.get("/status/{execution_id}", dependencies=[Depends(require_api_key)])
async def get_status(execution_id: str):
    # Accept a full ARN of *this* state machine, or just the execution name (song_id).
    if execution_id.startswith("arn:"):
        if not execution_id.startswith(EXECUTION_ARN_PREFIX):
            raise HTTPException(status_code=400, detail="Execution belongs to another state machine")
        execution_arn = execution_id
    elif EXECUTION_NAME_RE.match(execution_id):
        execution_arn = EXECUTION_ARN_PREFIX + execution_id
    else:
        raise HTTPException(status_code=400, detail="Invalid execution id")

    try:
        response = sf_client.describe_execution(executionArn=execution_arn)
    except sf_client.exceptions.ExecutionDoesNotExist:
        raise HTTPException(status_code=404, detail="Execution not found")

    status = response["status"]  # RUNNING, SUCCEEDED, FAILED, TIMED_OUT, ABORTED

    if status == "SUCCEEDED":
        return {"status": "completed", "output": json.loads(response.get("output", "{}"))}
    if status == "RUNNING":
        return {"status": "processing", "output": None}
    return {"status": "failed", "error": response.get("cause", "Unknown error"), "output": None}
