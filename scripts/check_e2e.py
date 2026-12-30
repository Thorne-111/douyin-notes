import json
import pathlib
import requests

root = pathlib.Path(__file__).resolve().parent.parent
task_id = (root / "logs" / "e2e_task_id.txt").read_text(encoding="utf-8").strip()
base = "http://127.0.0.1:5178"

task = requests.get(f"{base}/api/tasks/{task_id}").json()["data"]
print(task["status"], task["stage"], task.get("note_id"), task.get("error_message"),
      round((task.get("duration_ms") or 0) / 1000, 1), "s")
for event in task["events"]:
    print(" ", event["type"], event["stage"], (event["message"] or "")[:70])

notes = requests.get(f"{base}/api/notes").json()["data"]
print("live notes:", notes["total"])
if notes["items"]:
    note_id = notes["items"][0]["id"]
    detail = requests.get(f"{base}/api/notes/{note_id}").json()["data"]
    print("note:", detail["note_version"], detail["category_name"],
          detail["summary_count"], len(detail["material"]["summary_points"]),
          detail["degraded_reason"])
    for index, point in enumerate(detail["material"]["summary_points"], 1):
        print(f"  {index}. {point[:60]}")
