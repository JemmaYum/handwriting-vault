# Jemma Handwriting Vault

一个本地优先的手写字体与手绘素材归档工具。字体流水线可以从文本生成书写
模板、裁切归档字形并组装 TTF；独立的素材流水线可以生成空白模板，再对手绘
内容进行裁切、命名和归档。

项目默认只监听本机地址，并将原始文本、手写图片、字形、字体成品和运行清单
排除在 Git 之外，适合在不公开个人字迹和素材的前提下分享程序代码。

## 功能

- 支持多个相互隔离的字体集，以及米字格和四线三格模板
- 生成 3600×4800 px 模板，并导入透明手写图层
- 归档、预览、标记重写字形，保留历史版本
- 使用 potrace 和 fontTools 构建 TrueType 字体
- 管理带名称、标签和备注的彩色手绘素材
- 提供 CLI 与仅绑定本机的 Web 控制台

## 快速开始

需要 Python 3.11 或更高版本。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

程序在 Windows 上按以下顺序探测模板提示字体：

```text
HF_FONT_PATH 环境变量
C:/Windows/Fonts/msyh.ttc
C:/Windows/Fonts/simhei.ttf
C:/Windows/Fonts/simsun.ttc
```

如需指定其他中文字体，在 PowerShell 中运行：

```powershell
$env:HF_FONT_PATH = "C:\Windows\Fonts\msyh.ttc"
```

该设置对当前 PowerShell 窗口有效。全部候选字体都找不到时，程序会停止并
给出相同的 Windows 配置指引。

构建 TTF 还需要 Windows 版
[potrace](https://potrace.sourceforge.net/)。任选一种方式安装：

```powershell
scoop install potrace
```

```powershell
choco install potrace
```

也可以从官网下载安装包并把 `potrace.exe` 所在目录加入 `PATH`。仓库不会
提交第三方可执行文件。若不想修改 `PATH`，可设置：

```powershell
$env:POTRACE_PATH = "C:\Tools\potrace\potrace.exe"
```

确认命令可用：

```powershell
python hf.py --help
python -m unittest discover -s tests -v
```

## 字体流水线

从 UTF-8 文本文件生成模板：

```powershell
python hf.py add C:\path\to\文本.txt
python hf.py add --set scrawl --text "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
```

也可以直接传入文本：

```powershell
python hf.py add --text "直接贴文本"
```

新字符会在各字体集内按首次出现的顺序去重、独立分页。default 模板保存为
`templates/default/page_001.png`，其他集例如保存为
`templates/scrawl/scrawl_page_001.png`。重复执行同一输入不会重复登记，也不会生成
空页。每次有清单变更时会同时更新 `manifest.json` 和便于人工查看的
`manifest.csv`；输入原文会以内容哈希命名并存入 `sources/`。

首次启动会创建 `fontsets.json` 和 default 字体集。旧版 manifest、`glyphs/`
及字体模板会先备份 manifest，再自动迁移到 default 子目录；迁移可重复执行。
新字体集可在 Web 控制台创建，并选择米字格或四线三格，创建后格子样式固定。

把模板导入同为 3600×4800 px 的 Procreate 画布并放在底层。书写完成后，只
导出透明的手写图层，文件名保持与模板完全一致（例如
`page_001.png`），然后放入 `inbox/`，供后续 `ingest` 使用。

处理 `inbox/` 中的所有手写页：

```powershell
python hf.py ingest
python hf.py ingest --set scrawl
```

成功识别的字形会按 600×600 原始格子保存到 `glyphs/<set_id>/`，不会裁去四周空白。
处理成功的整页会移动到 `inbox/processed/`。尺寸错误、页码未登记或没有
透明像素的图片会保留在 `inbox/`，终端会说明原因。重新导出同名页面并再次
执行 `ingest`，可覆盖已有字形。

全量重建字体：

```powershell
python hf.py build
python hf.py build --set scrawl
python hf.py build --all
```

程序只收录 `status=archived` 的记录，跳过 `pending`。每个字形按 alpha
阈值生成 PBM，经 potrace 描摹为 SVG，再由 fontTools 转成 TrueType 二次
曲线。每个字体集使用自己的 family name，输出为
`font/<family_name>.ttf`。

## 本地 Web 控制台

安装依赖后运行：

```powershell
python hf.py ui
```

服务只绑定 `127.0.0.1:8787`，启动后会自动打开默认浏览器。页面可以：

- 在顶部切换字体集，或创建带独立 family name 和格子样式的新字体集
- 查看总字符、已归档、pending、模板页数和最近字体构建时间
- 粘贴文本、生成并下载新模板
- 拖入经微信改名的多个 PNG，并为每个文件手动选择模板页码
- 按页查看已归档字形和 pending 字符，点击字形可放大
- 在预览墙标记不满意的字形，并集中生成新的重写模板
- 一键全量构建并下载 TTF
- 生成素材模板、逐格命名彩色素材，以及搜索、编辑和删除素材

端口配置位于 `ui_config.py`，也可在当前 PowerShell 窗口临时设置：

```powershell
$env:HF_UI_PORT = "8787"
python hf.py ui
```

停止服务时回到启动它的 PowerShell 窗口按 `Ctrl+C`。

> [!WARNING]
> Web 控制台没有身份认证，设计用途仅限本机。不要把 `HOST` 改成公网地址，
> 也不要通过端口转发将它暴露到不可信网络。

## 集中重写字形

在 Web 控制台的字形预览墙中，点击已归档字形卡片下方的“标记重写”。
页面顶部会显示当前标记数；点击“生成重写页”并确认后，系统会把这些字符
集中排入页码继续递增的新模板，页眉带有 `REWRITE` 标记。生成后可直接下载
模板。

也可以在 Web 控制台完成标记后，通过 CLI 生成：

```powershell
python hf.py rewrite-page --set scrawl
```

生成重写页不会停用或删除现有字形。字符的当前 `page/row/col` 会更新到
重写页位置，但旧 PNG 会继续供字体构建使用。把完成的透明手写页按原文件名
放入 `inbox/` 并执行 `python hf.py ingest` 后，只有实际写过的格子才会覆盖：

- 成功覆盖时，旧字形移入 `glyphs/<set_id>/history/`，旧位置和文件记录追加到该字符
  的 `history`。
- 未写的格子不会影响现有字形，摘要会提示“仍使用旧字形”，以后仍可重新
  导出同一重写页入库。

旧版 `manifest.json` 无需手工迁移。读取时缺少的 `rewrite` 和 `history`
会采用 `false` 与空列表，并在下一次保存 manifest 时自动补全。

## 手绘素材线

素材线与字体登记完全独立。生成一页 4×5 的空白素材模板：

```powershell
python hf.py asset-template
```

模板保存为 `templates/asset_page_001.png`。在 3600×4800 的 Procreate
画布中绘制后，只导出透明绘画图层。打开 Web 控制台，在“素材页入库”中拖入
PNG 并选择对应素材页。系统会：

1. 按 `layout.asset_cell_bbox(row, col)` 裁出 20 个大格。
2. 跳过没有足够墨量的格子。
3. 保留 RGBA 原色，trim 透明边并默认保留 20px padding。
4. 等你逐格填写名称、标签和备注后，分配 `a0001.png` 这类文件名。
5. 把素材登记到 `assets.json` 和 `assets.csv`，原页移入
   `inbox/processed/`。

素材墙支持搜索、按标签筛选、编辑、复制绝对文件路径和删除。重复提交同一
素材页会新增记录，不会替换旧素材；需要替换时请先删除旧素材。

trim 留白可在 `asset_config.py` 中调整：

```python
TRIM_PADDING = 20
```

## 目录

```text
hf.py           单一 CLI 入口
layout.py       所有版面几何的唯一来源
font_config.py  字体构建配置
asset_config.py 素材 trim 配置
ui_config.py    本地控制台端口配置
web/            单个 HTML 控制台模板
fontsets.json   字体集、family name 与格子样式
templates/      按 set_id 隔离的字形模板，以及根目录素材模板
inbox/          待处理的透明手写页及 processed/ 已处理页
glyphs/         按 set_id 隔离的 600×600 单字图及 history/ 历史版本
assets/         按 a0001.png 命名的彩色手绘素材
font/           build 生成的 TTF 字体
sources/        原始输入文本存档
manifest.json   字形机器可读登记表
manifest.csv    字形人工查看登记表
assets.json     素材页与素材登记表
assets.csv      素材人工查看登记表
```

首次运行会自动创建所需的数据目录。上表中的 `assets/`、`font/`、`glyphs/`、
`inbox/`、`sources/`、`templates/` 以及对应 JSON/CSV 清单均属于本地工作数据，
默认由 `.gitignore` 排除。`tools/` 也被排除，避免误提交本机下载的第三方二进制
文件。克隆仓库后无需手工创建这些目录。

`layout.cell_bbox(row, col)` 返回每格精确的 Pillow 裁切框
`(left, top, right, bottom)`，其中右、下边界不包含在裁切区域内。模板绘制和
`ingest` 裁切共同使用这一函数，不能另算坐标。空格检测参数
`INK_ALPHA_THRESHOLD` 和 `MIN_INK_PIXELS` 也可在 `layout.py` 中调整。

第三阶段参数集中在 `font_config.py`：字体家族名、potrace 路径、alpha
二值化阈值、除斑大小、side bearing 和输出文件名均可修改。默认
`unitsPerEm=1000`，600×600 格子的顶部映射到 880，底部映射到 -120。

汉字与全角标点默认使用按墨迹宽度计算的紧凑字距：

```python
CJK_ADVANCE_MODE = "proportional"
CJK_SIDE_BEARING = 70
PUNCT_SIDE_BEARING = 90
CJK_MIN_ADVANCE = 260
```

如需恢复每个汉字固定占满 1000 units 的旧行为，把
`CJK_ADVANCE_MODE` 改为 `"fixed"`。两种模式都只改变水平方向，字形的垂直
位置不会移动；拉丁字母、数字和半角标点仍使用原来的 `SIDE_BEARING`。

## 数据与隐私

这个项目处理的内容很容易包含可识别个人身份的字迹、私人原文和创作素材。
公开仓库前请先运行：

```powershell
git status --short --ignored
git diff --cached
```

确认暂存区中没有以下内容：

- `.env`、访问令牌、私钥或带凭据的本地配置
- 原始文本、手写模板、导入页、单字图片和素材图片
- 生成的 TTF、manifest、历史备份或第三方可执行文件

`.gitignore` 只能阻止尚未跟踪的文件。如果这些文件已经进入 Git 历史，仅更新
忽略规则并不能将它们从历史中移除；发布前需要先从索引或历史中清理。

## 许可证

仓库目前没有附带开源许可证。公开可见不等于自动授予复制、修改、分发或商用
权限；如果希望他人复用或参与项目，请在发布前选择并添加合适的许可证。