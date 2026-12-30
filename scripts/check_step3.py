"""验证三件新东西：PATCH 写修订、resummarize 真跑模型、全库 zip 快照。"""

import io
import json
import pathlib
import zipfile

import requests

BASE = "http://127.0.0.1:5178"
root = pathlib.Path(__file__).resolve().parent.parent

notes = requests.get(f"{BASE}/api/notes").json()["data"]
if not notes["items"]:
    raise SystemExit("库里没有笔记，先跑一次任务")
note_id = notes["items"][0]["id"]

# 1) PATCH 两级修订
print("== PATCH 写修订")
requests.patch(f"{BASE}/api/notes/{note_id}", json={"my_thoughts": "先记一句：MCP 是工具适配层"})
requests.patch(f"{BASE}/api/notes/{note_id}", json={"my_thoughts": "先记一句：MCP 是工具适配层"})  # 同内容，不该重复存档
revisions = requests.get(f"{BASE}/api/notes/{note_id}/revisions").json()["data"]
print("修订数:", len(revisions), [(r["rev_no"], r["author"], r["changed_fields"]) for r in revisions])

# 2) resummarize 真跑
print("\n== resummarize")
response = requests.post(f"{BASE}/api/notes/{note_id}/resummarize")
print("status:", response.status_code, response.json())
task_id = response.json()["data"]["task_id"]
revision_before = len(revisions)

import time

for _ in range(60):
    time.sleep(2)
    task = requests.get(f"{BASE}/api/tasks/{task_id}").json()["data"]
    if task["status"] in {"succeeded", "failed"}:
        break
print("task:", task["status"], task.get("error_message"), task["duration_ms"], "ms")
detail = requests.get(f"{BASE}/api/notes/{note_id}").json()["data"]
print("note:", detail["note_version"], detail["summary_count"], detail["degraded_reason"])
for index, point in enumerate(detail["material"]["summary_points"], 1):
    print(f"  {index}. {point[:70]}")
revisions = requests.get(f"{BASE}/api/notes/{note_id}/revisions").json()["data"]
print("修订数:", len(revisions), "新增:", len(revisions) - revision_before)

# 3) 全库 zip
print("\n== 全库 zip")
response = requests.get(f"{BASE}/api/export.zip")
print("status:", response.status_code, "bytes:", len(response.content),
      "count:", response.headers.get("X-Note-Count"))
out = root / "logs" / "export-snapshot.zip"
out.write_bytes(response.content)
with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
    for name in bundle.namelist():
        print("  ", name, bundle.getinfo(name).file_size, "bytes")
    index = bundle.read("INDEX.md").decode("utf-8")
    print("--- INDEX.md ---")
    print(index)
