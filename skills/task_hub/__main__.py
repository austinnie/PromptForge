# skills/task_hub/__main__.py
"""python -m skills.task_hub 把宮島的照片做成PPT"""
import json
import sys

from .skill import TaskHub

if __name__ == "__main__":
    hub = TaskHub()
    text = " ".join(sys.argv[1:]) or "索引统计"
    print(json.dumps(hub.execute(action="chat", text=text),
                     ensure_ascii=False, indent=2, default=str))
