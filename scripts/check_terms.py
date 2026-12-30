"""实跑验证术语表：预览、全库 dry-run、真重刷（对现有那篇笔记）。"""

import pathlib
import requests

BASE = "http://127.0.0.1:5178"
root = pathlib.Path(__file__).resolve().parent.parent

print("== 规则表")
terms = requests.get(f"{BASE}/api/terms").json()["data"]
print("规则数:", len(terms), "启用:", sum(1 for t in terms if t["enabled"]))
print("命中前 5:", [(t["wrong"], t["hit_count"]) for t in terms[:5]])

print("\n== 预览（不落库）")
sample = "第一句 TALKEN 与 PROMT，AENT 要写成 Agent，tokenizer 不能被误伤。"
preview = requests.post(f"{BASE}/api/terms/preview", json={"text": sample}).json()["data"]
print("before:", preview["before"])
print("after :", preview["after"])
print("hits  :", preview["hits"])

notes = requests.get(f"{BASE}/api/notes").json()["data"]
note_id = notes["items"][0]["id"]
before = requests.get(f"{BASE}/api/notes/{note_id}").json()["data"]["material"]["transcript"]

print("\n== 全库 dry-run")
dry = requests.post(f"{BASE}/api/terms/replay", json={"dry_run": True}).json()["data"]
print("扫描:", dry["scanned"], "需改:", dry["changed"], "命中:", dry["hits"])
after_dry = requests.get(f"{BASE}/api/notes/{note_id}").json()["data"]["material"]["transcript"]
print("dry-run 未写库:", after_dry == before)

print("\n== 真重刷（单篇）")
real = requests.post(f"{BASE}/api/terms/replay", json={"note_id": note_id}).json()["data"]
print("changed:", real["changed"], "hits:", real["hits"])
after = requests.get(f"{BASE}/api/notes/{note_id}").json()["data"]
transcript = after["material"]["transcript"]
print("长度:", len(before), "->", len(transcript))
residual = [w for w in ("TOLKN", "TOEN", "SKILLE", "ANO PICK", "AENT", "TOKN") if w in transcript]
print("残留错听词:", residual or "无")
revisions = requests.get(f"{BASE}/api/notes/{note_id}/revisions").json()["data"]
print("修订:", [(r["rev_no"], r["author"]) for r in revisions])

print("\n== 幂等性")
again = requests.post(f"{BASE}/api/terms/replay", json={"note_id": note_id}).json()["data"]
print("第二次 changed:", again["changed"], "(应为 0)")
