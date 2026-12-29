# skills/task_hub/skill.py
"""task_hub - 会话式任务路由：找本地资源 → 加工成成品，一句话完成。

两种入口：
  1. 自然语言（规则路由，零 LLM 依赖）：
       "更新索引"
       "找宮島的照片" / "搜索 Camera 相关文档"
       "把宮島的照片做成PPT" / "把简历相关文件做成Excel清单"
       "生成音乐：海边日落"（转交已有 music_generator 等 skill）
  2. 结构化任务（Muse / 上层对话组织好 spec 后调用）：
       execute(action="run", steps=[
           {"skill": "resource_index", "action": "search",
            "kwargs": {"query": "宮島", "kind": "image"}, "save_as": "found"},
           {"skill": "office_builder", "action": "pptx_from_items",
            "kwargs": {"title": "宮島图册", "items": "$found.items"}},
       ])
     "$found.items" 表示引用上一步结果字段。

已有 skill（生图/视频/音乐/语音等）通过 skills.registry 转交，
不重复实现；新 skill（resource_index/office_builder）直接调用。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

KIND_WORDS = {
    "照片": "image", "图片": "image", "图": "image",
    "音乐": "audio", "音频": "audio", "歌曲": "audio",
    "视频": "video",
    "文档": "document", "文章": "document", "简历": "document",
    "表格": "spreadsheet", "代码": "code",
}
OFFICE_WORDS = [
    (r"ppt|幻灯片|演示文稿", "pptx_from_items"),
    (r"excel|表格|清单|xlsx", "xlsx_from_items"),
    (r"word|文档报告|docx", "docx"),
]


class TaskHub:
    """会话任务路由与多步执行。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self._cache: Dict[str, Any] = {}

    def get_name(self) -> str:
        return "task_hub"

    # -- skill 实例 ---------------------------------------------------------
    def _skill(self, name: str):
        if name in self._cache:
            return self._cache[name]
        if name == "resource_index":
            from skills.resource_index import ResourceIndex
            inst = ResourceIndex(self.config.get(name))
        elif name == "office_builder":
            from skills.office_builder import OfficeBuilder
            inst = OfficeBuilder(self.config.get(name))
        else:
            from skills.registry import get_meta, import_skill_class
            meta = get_meta(name)
            if meta is None:
                raise ValueError(f"未注册的 skill: {name}")
            cls = import_skill_class(meta)
            try:
                inst = cls(self.config.get(name) or {})
            except TypeError:
                inst = cls()
        self._cache[name] = inst
        return inst

    def _call(self, name: str, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        inst = self._skill(name)
        return inst.execute(**kwargs)

    # -- 结构化多步任务 -------------------------------------------------------
    @staticmethod
    def _resolve(value: Any, ctx: Dict[str, Any]) -> Any:
        if isinstance(value, str) and value.startswith("$"):
            cur: Any = ctx
            for part in value[1:].split("."):
                cur = cur[part] if isinstance(cur, dict) else getattr(cur, part)
            return cur
        if isinstance(value, dict):
            return {k: TaskHub._resolve(v, ctx) for k, v in value.items()}
        if isinstance(value, list):
            return [TaskHub._resolve(v, ctx) for v in value]
        return value

    def _run_steps(self, steps: List[Dict[str, Any]]) -> Dict[str, Any]:
        ctx: Dict[str, Any] = {}
        log = []
        for i, step in enumerate(steps, 1):
            name = step["skill"]
            kwargs = self._resolve(step.get("kwargs") or {}, ctx)
            if step.get("action"):
                kwargs.setdefault("action", step["action"])
            r = self._call(name, kwargs)
            log.append({"step": i, "skill": name,
                        "status": r.get("status")})
            if r.get("status") != "success":
                return {"status": "error", "step": i, "skill": name,
                        "error": r.get("error"), "log": log}
            if step.get("save_as"):
                ctx[step["save_as"]] = r.get("result") or {}
            ctx["last"] = r.get("result") or {}
        return {"status": "success",
                "result": {"log": log, "output": ctx.get("last", {})}}

    # -- 自然语言路由 ---------------------------------------------------------
    def _chat(self, text: str) -> Dict[str, Any]:
        t = text.strip()
        # 1) 索引
        if re.search(r"更新索引|建索引|重新索引|扫描资源", t):
            return self._call("resource_index", {"action": "index"})
        if re.search(r"索引统计|有多少资源|资源统计", t):
            return self._call("resource_index", {"action": "stats"})

        # 2) 找资源 [并加工]
        m = re.search(
            r"(?:找|搜索|查找|搜一下|看看)(?:一下)?(.+?)(?:做成|生成|导出|$)",
            t)
        office_action = None
        for pat, act in OFFICE_WORDS:
            if re.search(pat, t, re.I) and re.search(r"做成|生成|导出", t):
                office_action = act
                break
        if m and (office_action or re.match(r"找|搜索|查找|搜", t)):
            query = m.group(1).strip(" 的了")
            kind = None
            for word, k in KIND_WORDS.items():
                if query.endswith(word):
                    kind = k
                    query = query[: -len(word)].strip(" 的")
                    break
            steps = [{"skill": "resource_index", "action": "search",
                      "kwargs": {"query": query, "kind": kind, "limit": 30},
                      "save_as": "found"}]
            if office_action == "docx":
                # Word：把命中清单写成章节（正文加工交给上层对话时用 run）
                found = self._call("resource_index", steps[0]["kwargs"])
                if found.get("status") != "success":
                    return found
                items = found["result"]["items"]
                sections = [{"heading": it.get("title") or it["name"],
                             "paragraphs": [it.get("snippet") or it["path"]]}
                            for it in items]
                return self._call("office_builder", {
                    "action": "docx", "title": f"{query} 资料汇编",
                    "sections": sections})
            if office_action:
                steps.append({
                    "skill": "office_builder", "action": office_action,
                    "kwargs": {"title": f"{query} 清单" if "xlsx" in office_action
                               else f"{query} 图册",
                               "items": "$found.items"}})
            return self._run_steps(steps)

        # 3) 转交已有生成类 skill（图/视频/音乐/语音/小说...）
        try:
            from skills.registry import find_by_keyword, get_meta
            hit = find_by_keyword(t)
        except Exception:
            hit = None
        if hit:
            name, _kw = hit
            meta = get_meta(name)
            intent = {"prompt": t, "original_text": t}
            if meta is not None and meta.kwargs_builder:
                kwargs = meta.kwargs_builder(intent)
            else:
                kwargs = {"prompt": t}
            kwargs.update(meta.config_overrides if meta else {})
            return self._call(name, kwargs)

        return {"status": "error",
                "error": "没听懂这个任务。可以试：'更新索引'、'找宮島的照片'、"
                         "'把宮島的照片做成PPT'、'生成音乐：海边日落'；"
                         "复杂任务请用 action='run' 传 steps。"}

    # -- 入口 ---------------------------------------------------------------
    def execute(self, action: str = "chat", **kwargs) -> Dict[str, Any]:
        try:
            if action == "run":
                return self._run_steps(kwargs.get("steps") or [])
            if action == "chat":
                return self._chat(kwargs.get("text", ""))
            return {"status": "error",
                    "error": f"未知 action: {action}（chat/run）"}
        except Exception as e:
            logger.exception("task_hub 执行失败")
            return {"status": "error", "error": str(e)}


if __name__ == "__main__":
    import json
    import sys
    hub = TaskHub()
    text = " ".join(sys.argv[1:]) or "索引统计"
    print(json.dumps(hub.execute(action="chat", text=text),
                     ensure_ascii=False, indent=2, default=str))
