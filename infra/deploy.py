"""
Deploy the generation pipeline with boto3 (no AWS CLI needed).

Usage (from the repo root; uses your ~/.aws credentials):
    python infra/deploy.py                 # deploy code + state machine
    python infra/deploy.py --dry-run       # only build + validate, change nothing

What it does:
  1. Backs up the live state machine definition and Lambda code to
     infra/.build/backup-<timestamp>/ (for rollback).
  2. Updates the code of the 4 zip Lambdas (tokens, timeouts, roles untouched).
  3. Validates and updates the state machine.
Env: AWS_REGION (default us-east-1), STATE_MACHINE (default music-architect-pipeline).
The account id is read from your credentials.
"""
import argparse
import io
import os
import time
import urllib.request
import zipfile
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "infra" / ".build"

LAMBDAS = {
    "music-architect-qwen-inference": "lambda_qwen_inference.py",
    "music-architect-generate-music": "lambda_generate_music.py",
    "music-architect-generate-cover": "lambda_generate_cover.py",
    "music-architect-finalize": "lambda_finalize.py",
}


def render(template: Path, region: str, account: str) -> str:
    text = template.read_text(encoding="utf-8")
    return text.replace("${AWS_REGION}", region).replace("${AWS_ACCOUNT_ID}", account)


def build_zip(src: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(ROOT / "lambda" / src, arcname=src)
    return buf.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    region = os.environ.get("AWS_REGION", "us-east-1")
    session = boto3.Session(region_name=region)
    account = session.client("sts").get_caller_identity()["Account"]
    sm_name = os.environ.get("STATE_MACHINE", "music-architect-pipeline")
    sm_arn = f"arn:aws:states:{region}:{account}:stateMachine:{sm_name}"

    lam = session.client("lambda")
    sfn = session.client("stepfunctions")

    definition = render(ROOT / "infra" / "state_machine.json", region, account)
    check = sfn.validate_state_machine_definition(definition=definition, type="STANDARD")
    if check["result"] != "OK":
        raise SystemExit(f"State machine definition invalid: {check['diagnostics']}")
    print(f"state machine definition: valid ({sm_arn})")

    zips = {fn: build_zip(src) for fn, src in LAMBDAS.items()}
    for fn, data in zips.items():
        print(f"built {fn}.zip ({len(data)} bytes)")

    if args.dry_run:
        print("dry run: nothing changed")
        return

    # ── Backup ──
    backup = BUILD / f"backup-{time.strftime('%Y%m%d-%H%M%S')}"
    backup.mkdir(parents=True, exist_ok=True)
    live = sfn.describe_state_machine(stateMachineArn=sm_arn)["definition"]
    (backup / "state_machine.json").write_text(live, encoding="utf-8")
    for fn in LAMBDAS:
        url = lam.get_function(FunctionName=fn)["Code"]["Location"]
        with urllib.request.urlopen(url, timeout=60) as r:
            (backup / f"{fn}.zip").write_bytes(r.read())
    print(f"backup saved to {backup}")

    # ── Lambdas ──
    for fn, data in zips.items():
        lam.update_function_code(FunctionName=fn, ZipFile=data)
        lam.get_waiter("function_updated_v2").wait(FunctionName=fn)
        print(f"updated {fn}")

    # ── State machine ──
    sfn.update_state_machine(stateMachineArn=sm_arn, definition=definition)
    print(f"updated state machine {sm_name}")
    print("done")


if __name__ == "__main__":
    main()
