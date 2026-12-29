# skills/office_builder/skill.py
"""office_builder - 把内容/本地资源加工成 PPT / Word / Excel。

输入是结构化 spec（由对话层/Muse 组织好），本 skill 只负责
可靠地生成文件，并可把本地图片嵌进 PPT/Word。

依赖：python-pptx / python-docx / openpyxl
    pip install python-pptx python-docx openpyxl
缺依赖时明确报错并给出安装命令，不静默降级。

用法：
    skill = OfficeBuilder()
    skill.execute(action="pptx", title="宮島之旅", slides=[
        {"title": "海辺", "bullets": ["夕日", "鳥居"],
         "image": r"E:\\...\\sea.png", "notes": "讲稿备注"}])
    skill.execute(action="docx", title="报告", sections=[
        {"heading": "概要", "paragraphs": ["..."], "bullets": ["..."]}])
    skill.execute(action="xlsx", title="清单", sheets=[
        {"name": "文件", "rows": [["名称", "路径"], ["a.png", "E:\\..."]]}])
    # 从检索结果直接生成 Excel 清单 / PPT 图册
    skill.execute(action="xlsx_from_items", items=[...], title="图片清单")
    skill.execute(action="pptx_from_items", items=[...], title="图册")
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

INSTALL_HINT = "pip install python-pptx python-docx openpyxl"


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _safe_name(title: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]', "_", title).strip() or "output"
    return name[:60]


class OfficeBuilder:
    """PPT / Word / Excel 生成。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = config or {}
        self.output_dir = Path(cfg.get(
            "output_dir", _project_root() / "output" / "office"))

    def get_name(self) -> str:
        return "office_builder"

    def _out_path(self, title: str, ext: str,
                  output: Optional[str] = None) -> Path:
        if output:
            p = Path(output)
        else:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            p = self.output_dir / f"{_safe_name(title)}_{stamp}{ext}"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    # -- PPT ----------------------------------------------------------------
    def _pptx(self, title: str, slides: List[Dict[str, Any]],
              subtitle: str = "", output: Optional[str] = None) -> Dict:
        try:
            from pptx import Presentation
            from pptx.util import Inches, Pt
        except ImportError:
            raise RuntimeError(f"缺 python-pptx，请先执行: {INSTALL_HINT}")
        prs = Presentation()
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
        cover = prs.slides.add_slide(prs.slide_layouts[0])
        cover.shapes.title.text = title
        if subtitle and len(cover.placeholders) > 1:
            cover.placeholders[1].text = subtitle
        for spec in slides:
            image = spec.get("image")
            bullets = spec.get("bullets") or []
            if image and Path(image).exists() and not bullets:
                slide = prs.slides.add_slide(prs.slide_layouts[5])  # 仅标题
                slide.shapes.title.text = spec.get("title", "")
                slide.shapes.add_picture(
                    image, Inches(0.6), Inches(1.3),
                    width=Inches(12.1), height=Inches(5.8))
            else:
                slide = prs.slides.add_slide(prs.slide_layouts[1])
                slide.shapes.title.text = spec.get("title", "")
                tf = slide.placeholders[1].text_frame
                tf.word_wrap = True
                for i, b in enumerate(bullets):
                    para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                    para.text = str(b)
                    para.font.size = Pt(24)
                if image and Path(image).exists():
                    slide.shapes.add_picture(
                        image, Inches(8.2), Inches(1.5),
                        width=Inches(4.5), height=Inches(5.2))
            if spec.get("notes"):
                slide.notes_slide.notes_text_frame.text = spec["notes"]
        path = self._out_path(title, ".pptx", output)
        prs.save(str(path))
        return {"file": str(path), "slides": len(prs.slides._sldIdLst)}

    # -- Word ---------------------------------------------------------------
    def _docx(self, title: str, sections: List[Dict[str, Any]],
              output: Optional[str] = None) -> Dict:
        try:
            from docx import Document
            from docx.shared import Inches
        except ImportError:
            raise RuntimeError(f"缺 python-docx，请先执行: {INSTALL_HINT}")
        doc = Document()
        doc.add_heading(title, level=0)
        for sec in sections:
            if sec.get("heading"):
                doc.add_heading(sec["heading"], level=1)
            for para in sec.get("paragraphs") or []:
                doc.add_paragraph(str(para))
            for b in sec.get("bullets") or []:
                doc.add_paragraph(str(b), style="List Bullet")
            image = sec.get("image")
            if image and Path(image).exists():
                doc.add_picture(image, width=Inches(5.5))
            rows = sec.get("table")
            if rows:
                table = doc.add_table(rows=0, cols=len(rows[0]))
                table.style = "Light Grid Accent 1"
                for row in rows:
                    cells = table.add_row().cells
                    for i, val in enumerate(row):
                        cells[i].text = str(val)
        path = self._out_path(title, ".docx", output)
        doc.save(str(path))
        return {"file": str(path), "sections": len(sections)}

    # -- Excel --------------------------------------------------------------
    def _xlsx(self, title: str, sheets: List[Dict[str, Any]],
              output: Optional[str] = None) -> Dict:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError:
            raise RuntimeError(f"缺 openpyxl，请先执行: {INSTALL_HINT}")
        wb = Workbook()
        wb.remove(wb.active)
        header_fill = PatternFill("solid", fgColor="D9E2F3")
        for spec in sheets:
            ws = wb.create_sheet(str(spec.get("name", "Sheet"))[:31])
            rows = spec.get("rows") or []
            for row in rows:
                ws.append([v for v in row])
            if rows:
                for cell in ws[1]:
                    cell.font = Font(bold=True)
                    cell.fill = header_fill
                ws.freeze_panes = "A2"
                ws.auto_filter.ref = ws.dimensions
                for col in range(1, len(rows[0]) + 1):
                    width = max(len(str(r[col - 1])) for r in rows
                                if len(r) >= col)
                    ws.column_dimensions[get_column_letter(col)].width = \
                        min(max(width + 2, 10), 60)
        if not wb.sheetnames:
            wb.create_sheet("Sheet")
        path = self._out_path(title, ".xlsx", output)
        wb.save(str(path))
        return {"file": str(path), "sheets": wb.sheetnames}

    # -- 从检索结果直接加工 ---------------------------------------------------
    def _xlsx_from_items(self, title: str, items: List[Dict],
                         output: Optional[str] = None) -> Dict:
        rows = [["名称", "类型", "大小(KB)", "修改时间", "标题/摘要", "路径"]]
        for it in items:
            mtime = ""
            if it.get("mtime"):
                mtime = datetime.fromtimestamp(it["mtime"]).strftime(
                    "%Y-%m-%d %H:%M")
            rows.append([it.get("name", ""), it.get("kind", ""),
                         round((it.get("size") or 0) / 1024, 1), mtime,
                         it.get("title") or it.get("snippet", ""),
                         it.get("path", "")])
        return self._xlsx(title, [{"name": "清单", "rows": rows}], output)

    def _pptx_from_items(self, title: str, items: List[Dict],
                         output: Optional[str] = None) -> Dict:
        slides = []
        for it in items:
            if it.get("kind") == "image":
                slides.append({"title": it.get("name", ""),
                               "image": it.get("path")})
            else:
                slides.append({
                    "title": it.get("title") or it.get("name", ""),
                    "bullets": [it.get("snippet") or it.get("path", "")]})
        return self._pptx(title, slides, output=output)

    # -- 入口 ---------------------------------------------------------------
    def execute(self, action: str = "pptx", **kwargs) -> Dict[str, Any]:
        try:
            title = kwargs.get("title", "未命名")
            output = kwargs.get("output")
            if action == "pptx":
                result = self._pptx(title, kwargs.get("slides") or [],
                                    kwargs.get("subtitle", ""), output)
            elif action == "docx":
                result = self._docx(title, kwargs.get("sections") or [],
                                    output)
            elif action == "xlsx":
                result = self._xlsx(title, kwargs.get("sheets") or [],
                                    output)
            elif action == "xlsx_from_items":
                result = self._xlsx_from_items(
                    title, kwargs.get("items") or [], output)
            elif action == "pptx_from_items":
                result = self._pptx_from_items(
                    title, kwargs.get("items") or [], output)
            else:
                return {"status": "error",
                        "error": f"未知 action: {action}（pptx/docx/xlsx/"
                                 "xlsx_from_items/pptx_from_items）"}
            return {"status": "success", "result": result}
        except Exception as e:
            logger.exception("office_builder 执行失败")
            return {"status": "error", "error": str(e)}
