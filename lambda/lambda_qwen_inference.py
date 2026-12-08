import json
import os
import urllib.error
import urllib.request
import time

HF_API_TOKEN = os.environ.get("HF_API_TOKEN", "")
HF_MODEL_ID  = os.environ.get("HF_MODEL_ID", "raedbelkacem/music-architect-qwen")
# The old api-inference.huggingface.co host is retired. Set HF_API_URL to
# wherever the model is actually served (e.g. a dedicated Inference Endpoint
# URL, which is the reliable option for a custom fine-tune).
HF_API_URL   = os.environ.get(
    "HF_API_URL",
    f"https://router.huggingface.co/hf-inference/models/{HF_MODEL_ID}",
)

SYSTEM_PROMPT = """You are an expert music producer. Generate music tags and metadata.
Always respond in valid JSON format only, no extra text."""

PROMPT_TEMPLATE = """Generate music production tags and lyrics for this description:
"{description}"

Respond with this exact JSON:
{{
  "prompt": "[Genre, BPM, Style, Mood, Instrument1, Instrument2, ...]",
  "lyrics": "song lyrics with [verse] [chorus] [bridge] tags",
  "categories": ["category1", "category2", "category3"]
}}"""

INSTRUMENTAL_TEMPLATE = """Generate music production tags for this description:
"{description}"

Respond with this exact JSON:
{{
  "prompt": "[Genre, BPM, Style, Mood, Instrument1, Instrument2, ...]",
  "lyrics": "[instrumental]",
  "categories": ["category1", "category2", "category3"]
}}"""


def call_hf(prompt: str) -> dict:
    payload = {
        "inputs": f"<|im_start|>system\n{SYSTEM_PROMPT}<|im_end|>\n<|im_start|>user\n{prompt}<|im_end|>\n<|im_start|>assistant\n",
        "parameters": {
            "max_new_tokens": 600,
            "temperature": 0.7,
            "top_p": 0.9,
            "do_sample": True,
            "return_full_text": False,
        }
    }

    data = json.dumps(payload).encode("utf-8")
    req  = urllib.request.Request(
        HF_API_URL,
        data=data,
        headers={
            "Authorization": f"Bearer {HF_API_TOKEN}",
            "Content-Type": "application/json",
        }
    )

    # Retry up to 3 times (model may be loading)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.loads(resp.read())
            if isinstance(result, list):
                return {"text": result[0].get("generated_text", ""), "ok": True}
            return {"text": str(result), "ok": True}
        except urllib.error.HTTPError as e:
            if e.code == 503:
                print(f"[HF] Model loading, retrying in 20s... (attempt {attempt+1})")
                time.sleep(20)
            else:
                return {"text": "", "ok": False, "error": f"HTTP {e.code}"}
        except Exception as ex:
            return {"text": "", "ok": False, "error": str(ex)}

    return {"text": "", "ok": False, "error": "Model still loading after retries"}


# ── Modal (backend/modal_app.py `llm` endpoint) — used when MODAL_LLM_URL is set ──
MODAL_LLM_URL = os.environ.get("MODAL_LLM_URL", "")
MODAL_KEY     = os.environ.get("MODAL_KEY", "")
MODAL_SECRET  = os.environ.get("MODAL_SECRET", "")


def call_modal(prompt: str) -> dict:
    body = {"system": SYSTEM_PROMPT, "user": prompt, "max_new_tokens": 600, "temperature": 0.7}
    req = urllib.request.Request(
        MODAL_LLM_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Modal-Key": MODAL_KEY,
            "Modal-Secret": MODAL_SECRET,
        },
        method="POST",
    )
    try:
        # A cold Modal container can take a few minutes to load the models;
        # requests over ~150 s are 303-redirected, which urllib follows.
        with urllib.request.urlopen(req, timeout=170) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        return {"text": result.get("text", ""), "ok": True}
    except urllib.error.HTTPError as e:
        return {"text": "", "ok": False, "error": f"HTTP {e.code}"}
    except Exception as ex:
        return {"text": "", "ok": False, "error": str(ex)}


def call_llm(prompt: str) -> dict:
    return call_modal(prompt) if MODAL_LLM_URL else call_hf(prompt)


LLM_BACKEND = MODAL_LLM_URL or HF_API_URL


def parse_output(text: str, instrumental: bool) -> dict:
    try:
        start = text.find("{")
        end   = text.rfind("}") + 1
        if start != -1 and end > start:
            parsed = json.loads(text[start:end])
            return {
                "prompt":     parsed.get("prompt", "[Pop, 120 BPM, Uplifting]"),
                "lyrics":     "[instrumental]" if instrumental else parsed.get("lyrics", ""),
                "categories": parsed.get("categories", ["Pop"])
            }
    except Exception:
        pass
    return {
        "prompt":     "[Pop, 120 BPM, Piano, Uplifting, Modern]",
        "lyrics":     "[instrumental]" if instrumental else "",
        "categories": ["Pop", "Modern"]
    }


def lambda_handler(event, context):
    print(f"[Qwen] Event keys: {list(event.keys())}")

    # Step Functions sends "generation_type" + "user_input" (see state_machine.json).
    # "type" / "payload" are kept as fallbacks for older test events.
    payload      = event.get("user_input") or event.get("payload") or {}
    gen_type     = event.get("generation_type") or event.get("type") or "from_description"
    rag_context  = event.get("rag_context") or ""
    if isinstance(rag_context, dict):
        rag_context = rag_context.get("context_string", "")
    instrumental = bool(payload.get("instrumental", False))

    print(f"[Qwen] generation_type={gen_type} instrumental={instrumental}")

    if gen_type == "from_description":
        description = payload.get("full_described_song", "")
    elif gen_type == "with_described_lyrics":
        # Lyrics are described by the user; the style comes from their prompt.
        description = payload.get("described_lyrics", "")
        style = payload.get("prompt", "")
        if style:
            description = f"{description}\nMusical style: {style}"
    elif gen_type == "with_lyrics":
        return {
            "llm_output": {
                "prompt":     payload.get("prompt", ""),
                "lyrics":     payload.get("lyrics", ""),
                "categories": ["Custom"]
            }
        }
    else:
        description = payload.get("full_described_song", "")

    if not description.strip():
        raise ValueError(f"Empty description for generation_type={gen_type}")

    template = INSTRUMENTAL_TEMPLATE if instrumental else PROMPT_TEMPLATE
    prompt   = template.format(description=description)
    if rag_context:
        prompt += f"\n\nMusical references:\n{rag_context}"

    result  = call_llm(prompt)
    if not result.get("ok"):
        print(f"[Qwen] ERROR: model call failed ({LLM_BACKEND}): {result.get('error')}")
        # Default: fail the song (credit is refunded) instead of silently
        # generating every track from the same generic fallback tags.
        if os.environ.get("QWEN_FALLBACK_ON_ERROR", "false").lower() != "true":
            raise RuntimeError(f"Qwen inference failed: {result.get('error')}")

    parsed  = parse_output(result.get("text", ""), instrumental)
    parsed["llm_fallback"] = not result.get("ok")

    print(f"[Qwen] prompt={parsed['prompt'][:80]}")
    print(f"[Qwen] categories={parsed['categories']}")

    return {"llm_output": parsed}