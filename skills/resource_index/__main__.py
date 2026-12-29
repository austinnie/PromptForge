# skills/resource_index/__main__.py
"""python -m skills.resource_index [index|search 关键词|stats]"""
import json
import sys

from .skill import ResourceIndex

if __name__ == "__main__":
    skill = ResourceIndex()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    if cmd == "index":
        print(json.dumps(skill.execute(action="index"),
                         ensure_ascii=False, indent=2))
    elif cmd == "search":
        r = skill.execute(action="search", query=" ".join(sys.argv[2:]))
        for it in r["result"]["items"]:
            print(f"[{it['kind']}] {it['path']}")
            if it["snippet"]:
                print(f"    {it['snippet']}")
        print(f"共 {r['result']['count']} 条")
    else:
        print(json.dumps(skill.execute(action="stats"),
                         ensure_ascii=False, indent=2))
