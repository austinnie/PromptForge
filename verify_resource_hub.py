# verify_resource_hub.py
"""resource_index + office_builder + task_hub 验证（临时数据，不动真实资源）。"""
import tempfile
from pathlib import Path

from skills.resource_index import ResourceIndex
from skills.office_builder import OfficeBuilder
from skills.task_hub import TaskHub

print("=" * 60)
print("resource_hub 验证")
print("=" * 60)

tmp = Path(tempfile.mkdtemp(prefix="pf_hub_test_"))
data = tmp / "data"
(data / "notes").mkdir(parents=True)
(data / "images").mkdir()
(data / "notes" / "miyajima.md").write_text(
    "# 宮島旅行メモ\n宮島の海辺で撮影。夕日と鳥居。\n", encoding="utf-8")
(data / "scores.csv").write_text("title,score\nCamera,90\n", encoding="utf-8")
(data / "密钥.txt").write_text("should never be indexed", encoding="utf-8")
try:
    from PIL import Image
    Image.new("RGB", (320, 200), (30, 90, 140)).save(data / "images" / "sea.png")
except ImportError:
    (data / "images" / "sea.png").write_bytes(b"\x89PNG")

cfg = {"roots": [str(data)], "db_path": str(tmp / "index.db")}
index = ResourceIndex(cfg)
r = index.execute(action="index")
print(f"[索引] {r['result']}")
assert r["result"]["total"] == 3, "密钥文件必须被排除，应为 3 个文件"

r = index.execute(action="search", query="宮島")
print(f"[检索 宮島] 命中 {r['result']['count']}: "
      f"{[i['name'] for i in r['result']['items']]}")
assert r["result"]["count"] >= 1

r = index.execute(action="search", query="密钥")
assert r["result"]["count"] == 0, "密钥内容不应可检索"
print("[安全] 密钥文件未进索引 ✅")

office = OfficeBuilder({"output_dir": str(tmp / "office")})
for action, kwargs in [
    ("pptx", {"title": "宮島之旅", "slides": [
        {"title": "海辺", "bullets": ["夕日", "鳥居"],
         "image": str(data / "images" / "sea.png")}]}),
    ("docx", {"title": "旅行报告", "sections": [
        {"heading": "概要", "paragraphs": ["宮島の海辺。"]}]}),
    ("xlsx", {"title": "成绩", "sheets": [
        {"name": "表", "rows": [["项目", "分数"], ["Camera", 90]]}]}),
]:
    r = office.execute(action=action, **kwargs)
    ok = r["status"] == "success" and Path(r["result"]["file"]).exists()
    print(f"[office {action}] {'✅' if ok else '❌'} {r}")
    assert ok

hub = TaskHub({"resource_index": cfg,
               "office_builder": {"output_dir": str(tmp / "office")}})
r = hub.execute(action="chat", text="找宮島的照片做成PPT")
print(f"[会话任务] {r}")
# sea.png 文件名/路径不含宮島，可能 0 命中；结构化任务再验一次全链路
r = hub.execute(action="run", steps=[
    {"skill": "resource_index", "action": "search",
     "kwargs": {"query": "sea", "kind": "image"}, "save_as": "found"},
    {"skill": "office_builder", "action": "pptx_from_items",
     "kwargs": {"title": "海图册", "items": "$found.items"}},
])
print(f"[多步任务 检索→PPT] {r}")
assert r["status"] == "success"
assert Path(r["result"]["output"]["file"]).exists()

print("\n" + "=" * 60)
print(f"全部通过 ✅  测试产物在 {tmp}")
print("=" * 60)
