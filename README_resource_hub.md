# Resource Hub：本地资源索引 + 会话式加工

在 PromptForge 里新增三个 skill，把「本地有很多资源」变成「一句话找资源、加工成成品」。

## 新增 skill

| skill | 作用 |
|---|---|
| `skills/resource_index` | 本地资源统一索引（SQLite FTS5 全文、增量更新）与快速检索 |
| `skills/office_builder` | 内容/检索结果 → PPT / Word / Excel（可嵌本地图片） |
| `skills/task_hub` | 会话任务路由：检索→加工串联；生图/音乐/视频/语音转交已有 skill |

## 首次使用

```bat
cd /d E:\SD_OpenVINO\PromptForge
pip install python-pptx python-docx openpyxl
python verify_resource_hub.py
python -m skills.resource_index index
python -m skills.resource_index search 宮島
python -m skills.task_hub 把宮島的照片做成PPT
```

## 默认索引范围（相对 E:\SD_OpenVINO）

ArtForge/output、ArtForge/assets、PromptForge/output、resume、
local_tech_wiki、pdf处理、austinnie.github.io、训练素材

改范围：`ResourceIndex({"roots": [r"E:\你的目录", ...]})`，
或在 task_hub 配置里传 `{"resource_index": {"roots": [...]}}`。

## 安全排除（自动）

文件名含 密钥/apiKey/credential/cookie/secret/token、.env、*.pem/*.key，
以及 models/.venv/node_modules/.git 等目录、模型权重文件，一律不进索引。

## 能力边界（第一版）

- 文档/表格/代码：全文检索（docx/pptx/xlsx 解析正文；pdf 需装 pypdf 才有正文，否则只按文件名）
- 图片/音频/视频：按文件名、路径、类型检索；内容理解（看图打标签）是第二版，接 image_curator 批量打标后写入索引
- 语义检索（意思相近但词不同）：第二版加本地 embedding；第一版是关键词全文，速度快、零依赖
- PPT/Word 的内容组织：task_hub 规则版只做清单/图册/汇编；要「写一份有观点的报告」时，由 Muse 对话层组织 spec 后用 `action="run"` 的 steps 调用

## 和 Muse 对话的配合方式

你在这里说一句话（例：「把最近的宫岛照片和笔记做成 PPT」），
Muse 组织 steps 写入本地任务，task_hub 执行，成品落在
`PromptForge\output\office\`。
