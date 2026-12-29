# skills/resource_index/skill.py
"""resource_index - 本地资源智能索引与检索。

把散落在 E:\\SD_OpenVINO 各项目里的文档 / 图片 / 音频 / 视频 / 表格
统一索引到 SQLite（FTS5 全文），之后一句话就能快速找到。

设计原则：
  - 增量索引：按 mtime+size 判断，未变化的文件不重读内容
  - 安全排除：密钥 / cookie / .env / 模型权重 / 虚拟环境一律不进索引
  - 零硬依赖：纯标准库；docx/pptx/xlsx 用 zip+xml 解析正文
  - 中文检索：FTS5 trigram 分词（SQLite>=3.34），不支持时退回 LIKE

用法（与其它 skill 一致）：
    skill = ResourceIndex()
    skill.execute(action="index")                       # 建/更新索引
    skill.execute(action="search", query="宮島 海辺")    # 检索
    skill.execute(action="search", query="夕日", kind="image")
    skill.execute(action="stats")
    skill.execute(action="recent", limit=20)
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import sqlite3
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from xml.etree import ElementTree as ET

logger = logging.getLogger(__name__)

# 默认配置：索引哪些目录（相对 PromptForge 上一级，即 E:\SD_OpenVINO）
DEFAULT_ROOTS = [
    "ArtForge/output",
    "ArtForge/assets",
    "PromptForge/output",
    "resume",
    "local_tech_wiki",
    "pdf处理",
    "austinnie.github.io",
    "训练素材",
]

EXCLUDE_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".idea",
    ".vscode", "models", "checkpoints", ".cache", "site-packages",
}
# 文件名命中即排除（密钥类，绝不进索引）
EXCLUDE_FILE_PATTERNS = [
    "*密钥*", "*apiKey*", "*apikey*", "*api_key*", ".env", ".env.*",
    "*credential*", "*cookie*", "*secret*", "*token*", "*.pem", "*.key",
    "id_rsa*", "*.pfx", "*.p12",
]
# 模型权重等大文件不索引正文（连元数据也跳过，避免污染结果）
SKIP_EXTS = {
    ".ckpt", ".pth", ".pt", ".safetensors", ".bin", ".onnx", ".gguf",
    ".exe", ".dll", ".pyc", ".7z", ".zip", ".rar", ".tar", ".gz",
}
KIND_BY_EXT = {e: k for k, exts in {
    "image": ".png .jpg .jpeg .webp .bmp .gif .tiff",
    "audio": ".mp3 .wav .flac .m4a .ogg .mid .midi",
    "video": ".mp4 .mov .mkv .avi .webm",
    "document": ".md .txt .docx .pdf .pptx .html .htm .rtf",
    "spreadsheet": ".xlsx .xls .csv .tsv",
    "code": ".py .js .ts .json .yaml .yml .toml .sh .bat .ps1",
}.items() for e in exts.split()}

TEXT_EXTS = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml",
             ".toml", ".html", ".htm", ".py", ".js", ".ts", ".log"}
MAX_TEXT_BYTES = 2 * 1024 * 1024      # 单文件正文上限
MAX_INDEX_FILE_BYTES = 500 * 1024 * 1024


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _is_excluded(path: Path) -> bool:
    name = path.name.lower()
    return any(fnmatch.fnmatch(name, pat.lower())
               for pat in EXCLUDE_FILE_PATTERNS)


def _title_of(text: str) -> str:
    for line in text.splitlines():
        line = line.strip().lstrip("# ").strip()
        if line:
            return line[:120]
    return ""


def _snippet_of(text: str, terms: List[str]) -> str:
    low = text.lower()
    for t in terms:
        i = low.find(t.lower())
        if i >= 0:
            return text[max(0, i - 40):i + 80].replace("\n", " ")
    return ""


# 正文提取（纯标准库）
def _xml_texts(zf: zipfile.ZipFile, names: List[str]) -> str:
    parts = []
    for name in names:
        try:
            root = ET.fromstring(zf.read(name))
        except Exception:
            continue
        parts += [el.text.strip() for el in root.iter()
                  if el.text and el.text.strip()]
    return "\n".join(parts)


def extract_text(path: Path) -> str:
    ext = path.suffix.lower()
    try:
        if ext in TEXT_EXTS:
            raw = path.read_bytes()[:MAX_TEXT_BYTES]
            for enc in ("utf-8", "utf-16", "gbk", "shift_jis"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", errors="ignore")
        if ext in (".docx", ".pptx", ".xlsx"):
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
                if ext == ".docx":
                    sel = [n for n in names if n.startswith("word/document")]
                elif ext == ".pptx":
                    sel = sorted(n for n in names
                                 if re.match(r"ppt/slides/slide\d+\.xml$", n))
                else:
                    sel = [n for n in names if "sharedStrings" in n]
                return _xml_texts(zf, sel)[:MAX_TEXT_BYTES]
        if ext == ".pdf":
            PdfReader = None
            for mod in ("pypdf", "PyPDF2"):  # 可选依赖
                try:
                    PdfReader = __import__(mod).PdfReader
                    break
                except ImportError:
                    continue
            if PdfReader is None:
                return ""  # 无解析库时只索引文件名/路径
            reader = PdfReader(str(path))
            return "\n".join((p.extract_text() or "")
                             for p in reader.pages[:50])[:MAX_TEXT_BYTES]
    except Exception as e:
        logger.debug(f"正文提取失败 {path}: {e}")
    return ""


# Skill
class ResourceIndex:
    """本地资源索引：index / search / stats / recent。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = config or {}
        root = _project_root()
        self.db_path = Path(cfg.get(
            "db_path", root / "output" / "resource_index.db"))
        roots = cfg.get("roots") or DEFAULT_ROOTS
        base = root.parent  # E:\SD_OpenVINO
        self.roots: List[Path] = []
        for r in roots:
            p = Path(r)
            self.roots.append(p if p.is_absolute() else base / p)
        self._fts_trigram: Optional[bool] = None
        self._fts_available = False

    def get_name(self) -> str:
        return "resource_index"

    # -- DB -----------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # GUI/Web/定时任务可能并发访问：WAL 允许读写并行，busy_timeout 等锁而非直接报 locked
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        for pragma in ("PRAGMA journal_mode=WAL", "PRAGMA busy_timeout=30000",
                       "PRAGMA synchronous=NORMAL"):
            try:
                conn.execute(pragma)
            except sqlite3.Error:
                pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS files (
                path TEXT PRIMARY KEY,
                name TEXT, ext TEXT, kind TEXT,
                size INTEGER, mtime REAL,
                title TEXT, text TEXT,
                indexed_at REAL
            )""")
        if self._fts_trigram is None:
            for suffix, trigram in ((", tokenize='trigram'", True),
                                    ("", False)):
                try:
                    conn.execute(
                        "CREATE VIRTUAL TABLE IF NOT EXISTS files_fts "
                        f"USING fts5(path, name, title, text{suffix})")
                    self._fts_trigram, self._fts_available = trigram, True
                    break
                except sqlite3.Error:
                    self._fts_trigram = False
                    self._fts_available = True
                except sqlite3.Error:
                    self._fts_trigram = False
        self._commit(conn)
        return conn

    @staticmethod
    def _commit(conn: sqlite3.Connection) -> None:
        for attempt in range(6):
            try:
                conn.commit()
                return
            except sqlite3.OperationalError as e:
                if "locked" not in str(e).lower() or attempt == 5:
                    raise
                time.sleep(0.5 * (attempt + 1))

    def _delete(self, conn: sqlite3.Connection, path: str) -> None:
        conn.execute("DELETE FROM files WHERE path=?", (path,))
        if self._fts_available:
            conn.execute("DELETE FROM files_fts WHERE path=?", (path,))

    # -- index --------------------------------------------------------------
    def _index(self, roots: Optional[List[str]] = None,
               full: bool = False, progress=None) -> Dict[str, Any]:
        scan_roots = [Path(r) for r in roots] if roots else self.roots
        conn = self._connect()
        known = {} if full else {
            r["path"]: (r["size"], r["mtime"]) for r in conn.execute(
                "SELECT path, size, mtime FROM files")}
        seen, added, updated, skipped = set(), 0, 0, 0
        t0 = time.time()
        existing = []
        for root in scan_roots:
            if not root.exists():
                logger.warning(f"索引目录不存在，跳过: {root}")
                continue
            existing.append(root)
            logger.info(f"索引扫描: {root}")
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames
                               if d not in EXCLUDE_DIRS
                               and not d.startswith(".")]
                for fn in filenames:
                    p = Path(dirpath) / fn
                    ext = p.suffix.lower()
                    if ext in SKIP_EXTS or _is_excluded(p):
                        skipped += 1
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if st.st_size > MAX_INDEX_FILE_BYTES:
                        skipped += 1
                        continue
                    key = str(p)
                    seen.add(key)
                    if known.get(key) == (st.st_size, st.st_mtime):
                        continue  # 未变化，增量跳过
                    text = extract_text(p)
                    title = _title_of(text)
                    kind = KIND_BY_EXT.get(ext, "other")
                    conn.execute(
                        "INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?)",
                        (key, fn, ext, kind, st.st_size, st.st_mtime,
                         title, text, time.time()))
                    if self._fts_available:
                        conn.execute(
                            "DELETE FROM files_fts WHERE path=?", (key,))
                        conn.execute(
                            "INSERT INTO files_fts VALUES (?,?,?,?)",
                            (key, fn, title, text))
                    if key in known:
                        updated += 1
                    else:
                        added += 1
                    if progress and (added + updated) % 200 == 0:
                        progress(min(95, 5 + len(seen) % 90),
                                 f"新增 {added} 更新 {updated} 已扫描 {len(seen)}")
                    if (added + updated) % 1000 == 0:
                        self._commit(conn)
                        logger.info(f"索引进度: 新增 {added} 更新 {updated} "
                                    f"已扫描 {len(seen)}")
        # 清理已删除文件（仅限本次扫描根目录内）
        removed = 0
        # 只清理本次实际扫描到的根目录；目录不存在时保留旧记录
        prefixes = tuple(str(r) for r in existing)
        for row in conn.execute("SELECT path FROM files").fetchall():
            if prefixes and row["path"].startswith(prefixes) \
                    and row["path"] not in seen:
                self._delete(conn, row["path"])
                removed += 1
        self._commit(conn)
        total = conn.execute("SELECT COUNT(*) c FROM files").fetchone()["c"]
        conn.close()
        return {"added": added, "updated": updated, "removed": removed,
                "skipped": skipped, "total": total,
                "seconds": round(time.time() - t0, 2),
                "db_path": str(self.db_path)}

    # -- search -------------------------------------------------------------
    def _search(self, query: str, kind: Optional[str] = None,
                limit: int = 20, ext=None, min_size=None, max_size=None,
                after=None, before=None) -> Dict[str, Any]:
        conn = self._connect()
        terms = [t for t in re.split(r"\s+", query.strip()) if t]
        rows: List[sqlite3.Row] = []
        if terms:
            # trigram 需要 >=3 字符；短词走 LIKE
            fts_terms = [t for t in terms if len(t) >= 3]
            if fts_terms:
                match = " AND ".join(
                    '"' + t.replace('"', '""') + '"' for t in fts_terms)
                try:
                    rows = conn.execute(
                        "SELECT f.* FROM files_fts JOIN files f "
                        "ON f.path = files_fts.path "
                        "WHERE files_fts MATCH ? "
                        "ORDER BY bm25(files_fts) LIMIT ?",
                        (match, limit * 10)).fetchall()
                except sqlite3.Error:
                    rows = []
            if not rows:
                cond = " AND ".join(
                    "(name LIKE ? OR title LIKE ? OR text LIKE ? OR path LIKE ?)"
                    for _ in terms)
                params = [f"%{t}%" for t in terms for _ in range(4)]
                rows = conn.execute(
                    f"SELECT * FROM files WHERE {cond} "
                    "ORDER BY mtime DESC LIMIT ?",
                    (*params, limit * 10)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM files ORDER BY mtime DESC LIMIT ?",
                (limit * 10,)).fetchall()
        items = []
        for r in rows:
            if kind and r["kind"] != kind:
                continue
            if ext and r["ext"] != (ext if ext.startswith('.') else '.'+ext):
                continue
            if min_size is not None and r["size"] < int(min_size):
                continue
            if max_size is not None and r["size"] > int(max_size):
                continue
            if after is not None and r["mtime"] < float(after):
                continue
            if before is not None and r["mtime"] > float(before):
                continue
            snippet = _snippet_of(r["text"] or "", terms)
            items.append({
                "path": r["path"], "name": r["name"], "kind": r["kind"],
                "ext": r["ext"], "size": r["size"], "mtime": r["mtime"],
                "title": r["title"], "snippet": snippet,
            })
            if len(items) >= limit:
                break
        conn.close()
        return {"query": query, "kind": kind, "count": len(items),
                "items": items}

    def _stats(self) -> Dict[str, Any]:
        conn = self._connect()
        by_kind = {r["kind"]: r["c"] for r in conn.execute(
            "SELECT kind, COUNT(*) c FROM files GROUP BY kind")}
        total = sum(by_kind.values())
        conn.close()
        return {"total": total, "by_kind": by_kind,
                "roots": [str(r) for r in self.roots],
                "db_path": str(self.db_path)}

    def _duplicates(self, limit: int = 50) -> Dict[str, Any]:
        conn = self._connect()
        rows = conn.execute(
            "SELECT name, size, COUNT(*) c, GROUP_CONCAT(path, '\n') paths "
            "FROM files WHERE size>0 GROUP BY name, size HAVING c>1 "
            "ORDER BY size*c DESC LIMIT ?", (limit,)).fetchall()
        conn.close()
        groups = [{"name": r["name"], "size": r["size"], "count": r["c"],
                   "wasted": r["size"] * (r["c"] - 1),
                   "paths": r["paths"].split("\n")} for r in rows]
        return {"count": len(groups),
                "wasted_bytes": sum(g["wasted"] for g in groups),
                "groups": groups}

    # -- 入口 ---------------------------------------------------------------
    def execute(self, action: str = "search", **kwargs) -> Dict[str, Any]:
        limit = int(kwargs.get("limit", 20))
        actions = {
            "index": lambda: self._index(
                kwargs.get("roots"), bool(kwargs.get("full", False)),
                kwargs.get("_progress")),
            "search": lambda: self._search(
                kwargs.get("query", ""), kwargs.get("kind"), limit,
                kwargs.get("ext"), kwargs.get("min_size"),
                kwargs.get("max_size"), kwargs.get("after"),
                kwargs.get("before")),
            "recent": lambda: self._search("", kwargs.get("kind"), limit),
            "duplicates": lambda: self._duplicates(limit),
            "stats": self._stats,
        }
        if action not in actions:
            return {"status": "error",
                    "error": f"未知 action: {action}（index/search/stats/recent/duplicates）"}
        try:
            return {"status": "success", "result": actions[action]()}
        except Exception as e:
            logger.exception("resource_index 执行失败")
            return {"status": "error", "error": str(e)}


