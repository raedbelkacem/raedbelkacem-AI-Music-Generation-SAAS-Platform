"""
Lambda 1: music-architect-rag-context
======================================
Triggered by Step Functions as the first state.

Storage strategy: ChromaDB files live in S3.
On cold start  → sync from S3 to /tmp/chromadb (~200MB, once per container)
On warm start  → reuse cached /tmp/chromadb (instant)

Lambda config:
  Memory:           1024 MB
  Ephemeral storage:/tmp = 1024 MB  (set in Lambda → Configuration → General)
  Timeout:          60s
  IAM:              s3:GetObject, s3:ListBucket on music-architect-ai-bucket
  Env vars:
    S3_BUCKET_NAME        = music-architect-ai-bucket
    CHROMA_S3_PREFIX      = chromadb/
    CHROMA_LOCAL_PATH     = /tmp/chromadb
    CHROMA_COLLECTION     = music_triplets
    EMBEDDING_MODEL       = BAAI/bge-small-en-v1.5
    RAG_TOP_K             = 5
"""
import sys
# ChromaDB needs sqlite >= 3.35. The Docker image (rag.Dockerfile) provides a
# new libsqlite3 via LD_PRELOAD; a zip deploy can ship pysqlite3-binary instead.
try:
    __import__("pysqlite3")
    sys.modules["sqlite3"] = sys.modules.pop("pysqlite3")
except ImportError:
    pass
import json
import os
import shutil
import time
import boto3
import chromadb
from chromadb.utils import embedding_functions

# ─────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────
AWS_REGION       = os.environ.get("AWS_REGION", "us-east-1")
S3_BUCKET        = os.environ.get("S3_BUCKET_NAME", "music-architect-ai-bucket")
CHROMA_S3_PREFIX = os.environ.get("CHROMA_S3_PREFIX", "chromadb/")
CHROMA_LOCAL     = os.environ.get("CHROMA_LOCAL_PATH", "/tmp/chromadb")
COLLECTION_NAME  = os.environ.get("CHROMA_COLLECTION", "music_triplets")
EMBEDDING_MODEL  = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
TOP_K            = int(os.environ.get("RAG_TOP_K", "5"))

s3_client = boto3.client("s3", region_name=AWS_REGION)

# ─────────────────────────────────────────────
# S3 → /tmp Sync (cold start only)
# ─────────────────────────────────────────────

# Module-level flag: persists across warm invocations in same container
_db_synced     = False
_collection    = None


def sync_chromadb_from_s3():
    """
    Download ChromaDB files from S3 to /tmp/chromadb.
    Only runs once per Lambda container lifetime (cold start).
    Subsequent warm invocations reuse the cached files.
    """
    global _db_synced

    if _db_synced and os.path.exists(CHROMA_LOCAL):
        print("[S3-Sync] Warm start — reusing cached ChromaDB")
        return

    print(f"[S3-Sync] Cold start — syncing s3://{S3_BUCKET}/{CHROMA_S3_PREFIX} → {CHROMA_LOCAL}")
    t0 = time.time()

    os.makedirs(CHROMA_LOCAL, exist_ok=True)

    paginator = s3_client.get_paginator("list_objects_v2")
    pages = paginator.paginate(Bucket=S3_BUCKET, Prefix=CHROMA_S3_PREFIX)

    file_count = 0
    total_bytes = 0

    for page in pages:
        for obj in page.get("Contents", []):
            s3_key   = obj["Key"]
            rel_path = s3_key[len(CHROMA_S3_PREFIX):]   # strip prefix
            if not rel_path:
                continue

            local_path = os.path.join(CHROMA_LOCAL, rel_path)
            os.makedirs(os.path.dirname(local_path), exist_ok=True)

            s3_client.download_file(S3_BUCKET, s3_key, local_path)
            file_count  += 1
            total_bytes += obj["Size"]

    elapsed = time.time() - t0
    print(f"[S3-Sync] Done: {file_count} files, "
          f"{total_bytes / (1024**2):.1f} MB in {elapsed:.1f}s")

    _db_synced = True


def get_collection():
    """
    Return the ChromaDB collection.
    Lazy-loaded and cached across warm invocations.
    """
    global _collection

    if _collection is not None:
        return _collection

    sync_chromadb_from_s3()

    embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name=EMBEDDING_MODEL
    )
    client = chromadb.PersistentClient(path=CHROMA_LOCAL)
    _collection = client.get_collection(
        name=COLLECTION_NAME,
        embedding_function=embedding_fn
    )
    print(f"[ChromaDB] Collection loaded: {_collection.count():,} documents")
    return _collection


# ─────────────────────────────────────────────
# RAG Retrieval
# ─────────────────────────────────────────────

def build_rag_context(docs: list, metadatas: list, distances: list) -> str:
    """
    Format retrieved triplets into a structured context block
    ready to prepend to the Qwen 2.5-7B system prompt.
    """
    lines = ["[RAG CONTEXT — Retrieved Musical References]"]
    for i, (doc, meta, dist) in enumerate(zip(docs, metadatas, distances), 1):
        similarity = round(1 - dist, 3)
        tags       = meta.get("response", "")
        query      = meta.get("user_query", "")
        lines.append(f"\n{i}. [similarity: {similarity}]")
        lines.append(f"   Context  : {doc[:300]}")
        if tags:
            lines.append(f"   ACE-Step : {tags}")
        if query:
            lines.append(f"   Query    : {query}")
    lines.append("\n[END RAG CONTEXT]")
    return "\n".join(lines)


# ─────────────────────────────────────────────
# Handler
# ─────────────────────────────────────────────

def lambda_handler(event, context):
    """
    Input (from Step Functions):
    {
        "type": "from_description" | "with_lyrics" | "with_described_lyrics",
        "payload": {
            "full_described_song": "...",   ← from_description
            "prompt": "...",                ← with_lyrics / with_described_lyrics
            "described_lyrics": "...",      ← with_described_lyrics
            "user_query": "...",            ← optional override
            "instrumental": false,
            "audio_duration": 180.0,
            "infer_step": 60,
            "guidance_scale": 15.0,
            "seed": -1
        }
    }

    Output (merged into Step Functions state as $.rag_context):
    {
        "rag_context": {
            "context_string":   "...",
            "retrieved_count":  5,
            "query_used":       "...",
            "top_similarity":   0.92,
            "sync_duration_s":  4.2
        }
    }
    """
    print(f"[RAG] Event: {json.dumps(event)[:400]}")
    t0 = time.time()

    payload = event.get("payload", event)

    # Best query string for semantic search
    query = (
        payload.get("full_described_song")
        or payload.get("described_lyrics")
        or payload.get("prompt")
        or payload.get("user_query")
        or ""
    ).strip()

    if not query:
        print("[RAG] No query found — returning empty context")
        return {
            "rag_context": {
                "context_string":  "",
                "retrieved_count": 0,
                "query_used":      "",
                "top_similarity":  0.0,
                "sync_duration_s": 0.0
            }
        }

    try:
        collection = get_collection()

        results = collection.query(
            query_texts=[query],
            n_results=TOP_K,
            include=["documents", "metadatas", "distances"]
        )

        docs      = results.get("documents", [[]])[0]
        metadatas = results.get("metadatas",  [[]])[0]
        distances = results.get("distances",  [[]])[0]

        context_string = build_rag_context(docs, metadatas, distances)
        top_sim = round(1 - distances[0], 3) if distances else 0.0
        elapsed = round(time.time() - t0, 2)

        print(f"[RAG] Retrieved {len(docs)} docs | top_similarity={top_sim} | {elapsed}s")

        return {
            "rag_context": {
                "context_string":  context_string,
                "retrieved_count": len(docs),
                "query_used":      query,
                "top_similarity":  top_sim,
                "sync_duration_s": elapsed
            }
        }

    except Exception as e:
        print(f"[RAG] ERROR: {e}")
        # Graceful degradation — never fail the whole pipeline over RAG
        return {
            "rag_context": {
                "context_string":  "",
                "retrieved_count": 0,
                "query_used":      query,
                "top_similarity":  0.0,
                "sync_duration_s": round(time.time() - t0, 2),
                "error":           str(e)
            }
        }
