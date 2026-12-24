import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import boto3
from botocore.config import Config

from b2_task_state import B2TaskState

mode = sys.argv[1]
project_id = os.environ["PROJECT_ID"]
task_id = os.environ["TASK_ID"]
store = B2TaskState.from_env(project_id)

expected = {
    "schema_version": 1,
    "project_id": project_id,
    "task_id": task_id,
    "status": "blocked",
    "steps": [
        {"id": "checkpoint-1", "done": True, "result": "persisted in run one"},
        {"id": "checkpoint-2", "done": False, "result": None},
    ],
    "history": [{"event": "checkpoint_saved", "run": "first"}],
    "llm_calls_used": 0,
    "tokens_used": 0,
}

if mode == "save":
    store.save(expected)
    loaded = store.load_task(task_id)
    if loaded != expected:
        raise SystemExit("B2 checkpoint immediate read-back did not match")
    print("PASS: real B2 checkpoint write and immediate read-back")
elif mode == "verify":
    task_state = store.load_task(task_id)
    active_state = store.load_current()
    if task_state != expected or active_state != expected:
        raise SystemExit("B2 checkpoint did not survive into the separate workflow run")
    if task_state["steps"][0]["done"] is not True or task_state["steps"][1]["done"] is not False:
        raise SystemExit("checkpoint recovery did not preserve completed-step state")
    print("PASS: separate Actions run recovered the exact B2 checkpoint")
    print("PASS: completed and pending steps, history, and budgets preserved")
    client = boto3.client(
        "s3",
        endpoint_url=os.environ["B2_ENDPOINT"],
        aws_access_key_id=os.environ["B2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["B2_SECRET_ACCESS_KEY"],
        region_name=os.environ["B2_REGION"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    prefix = f"{os.environ.get('B2_PREFIX', 'projects')}/{project_id}/state/"
    response = client.list_objects_v2(Bucket=os.environ["B2_BUCKET"], Prefix=prefix)
    objects = response.get("Contents", [])
    if objects:
        client.delete_objects(
            Bucket=os.environ["B2_BUCKET"],
            Delete={"Objects": [{"Key": item["Key"]} for item in objects], "Quiet": True},
        )
    print("PASS: removed isolated smoke-test checkpoint objects")
else:
    raise SystemExit("mode must be save or verify")
