"""
Music Architect — GPU models on Modal
=====================================
One GPU container serving three endpoints, called by the AWS Lambdas:

  llm    POST {system, user, max_new_tokens?, temperature?} -> {text}
  music  POST {prompt, lyrics, audio_duration, infer_step, guidance_scale, seed} -> {audio_b64, format}
  cover  POST {prompt} -> {image_b64, format}

All endpoints require Modal proxy auth (headers Modal-Key / Modal-Secret).
Files are returned base64-encoded; the Lambdas upload them to S3, so this app
needs no AWS credentials.

Setup (once):
  pip install modal
  modal setup                                   # log in
  modal run backend/modal_app.py::download_models   # pre-download ~30 GB of weights
  modal deploy backend/modal_app.py             # prints the 3 endpoint URLs
"""
import base64
import os
import tempfile
import threading
from typing import Optional

import modal
from pydantic import BaseModel, Field

app = modal.App("music-architect")

LLM_MODEL_ID = "Qwen/Qwen2.5-7B-Instruct"
IMAGE_MODEL_ID = "stabilityai/sdxl-turbo"
ACE_STEP_REPO = "ACE-Step/ACE-Step-v1-3.5B"
MAX_AUDIO_SECONDS = 60  # keep in sync with lambda/lambda_generate_music.py

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("git")
    .pip_install("torch", "transformers", "diffusers", "accelerate", "pydantic", "fastapi[standard]")
    .run_commands(
        "git clone https://github.com/ace-step/ACE-Step.git /tmp/ACE-Step",
        "cd /tmp/ACE-Step && pip install .",
    )
    .env({"HF_HOME": "/.cache/huggingface"})
)

# Same volume names as the original project, so existing caches are reused.
model_volume = modal.Volume.from_name("ace-step-models", create_if_missing=True)
hf_volume = modal.Volume.from_name("qwen-hf-cache", create_if_missing=True)
VOLUMES = {"/models": model_volume, "/.cache/huggingface": hf_volume}


@app.function(image=image, volumes=VOLUMES, timeout=3600)
def download_models():
    """Pre-download all weights so the first song doesn't hit Lambda timeouts."""
    from huggingface_hub import snapshot_download

    snapshot_download(ACE_STEP_REPO, cache_dir="/models")
    snapshot_download(LLM_MODEL_ID)
    snapshot_download(IMAGE_MODEL_ID, allow_patterns=["*.json", "*.txt", "*fp16*"])
    model_volume.commit()
    hf_volume.commit()
    print("All models downloaded.")


class LLMRequest(BaseModel):
    system: str = "You are a helpful assistant."
    user: str
    max_new_tokens: int = Field(default=600, ge=1, le=2048)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)


class MusicRequest(BaseModel):
    prompt: str
    lyrics: str = ""
    audio_duration: float = Field(default=60.0, gt=0, le=MAX_AUDIO_SECONDS)
    infer_step: int = Field(default=60, ge=1, le=200)
    guidance_scale: float = Field(default=15.0, ge=1, le=30)
    seed: Optional[int] = None


class CoverRequest(BaseModel):
    prompt: str


@app.cls(
    image=image,
    gpu="L40S",
    volumes=VOLUMES,
    # Stay warm between the steps of one song (llm -> music + cover).
    scaledown_window=120,
    timeout=900,
)
@modal.concurrent(max_inputs=4)
class MusicArchitect:
    @modal.enter()
    def load_models(self):
        import torch
        from acestep.pipeline_ace_step import ACEStepPipeline
        from diffusers import AutoPipelineForText2Image
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.music_model = ACEStepPipeline(
            checkpoint_dir="/models",
            dtype="bfloat16",
            torch_compile=False,
            cpu_offload=False,
            overlapped_decode=False,
        )

        self.tokenizer = AutoTokenizer.from_pretrained(LLM_MODEL_ID)
        self.llm_model = AutoModelForCausalLM.from_pretrained(
            LLM_MODEL_ID, torch_dtype="auto", device_map="auto"
        )

        self.image_pipe = AutoPipelineForText2Image.from_pretrained(
            IMAGE_MODEL_ID, torch_dtype=torch.float16, variant="fp16"
        )
        self.image_pipe.to("cuda")

        # Requests run concurrently in threads; each model handles one at a time.
        self.llm_lock = threading.Lock()
        self.music_lock = threading.Lock()
        self.image_lock = threading.Lock()

    @modal.fastapi_endpoint(method="POST", requires_proxy_auth=True)
    def llm(self, req: LLMRequest) -> dict:
        messages = [
            {"role": "system", "content": req.system},
            {"role": "user", "content": req.user},
        ]
        text = self.tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
        with self.llm_lock:
            inputs = self.tokenizer([text], return_tensors="pt").to(self.llm_model.device)
            output = self.llm_model.generate(
                inputs.input_ids,
                attention_mask=inputs.attention_mask,
                max_new_tokens=req.max_new_tokens,
                do_sample=req.temperature > 0,
                temperature=req.temperature if req.temperature > 0 else None,
                top_p=0.9 if req.temperature > 0 else None,
            )
        new_tokens = output[0][inputs.input_ids.shape[1]:]
        return {"text": self.tokenizer.decode(new_tokens, skip_special_tokens=True)}

    @modal.fastapi_endpoint(method="POST", requires_proxy_auth=True)
    def music(self, req: MusicRequest) -> dict:
        seed = req.seed if req.seed is not None and req.seed >= 0 else -1
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "song.wav")
            with self.music_lock:
                self.music_model(
                    prompt=req.prompt,
                    lyrics=req.lyrics or "[instrumental]",
                    audio_duration=req.audio_duration,
                    infer_step=req.infer_step,
                    guidance_scale=req.guidance_scale,
                    save_path=path,
                    manual_seeds=str(seed),
                )
            with open(path, "rb") as f:
                audio = f.read()
        return {"audio_b64": base64.b64encode(audio).decode("ascii"), "format": "wav"}

    @modal.fastapi_endpoint(method="POST", requires_proxy_auth=True)
    def cover(self, req: CoverRequest) -> dict:
        import io

        with self.image_lock:
            img = self.image_pipe(
                prompt=req.prompt, num_inference_steps=2, guidance_scale=0.0
            ).images[0]
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return {"image_b64": base64.b64encode(buf.getvalue()).decode("ascii"), "format": "png"}
