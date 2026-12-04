# 本地编辑图文

在仓库根目录启用 Python 3.12 环境，安装 `requirements.txt` 和 `python -m playwright install chromium`。在线工具调用 Gemini，读取 `GEMINI_API_KEY`，`--model` 或 `GEMINI_AUTHORING_MODEL` 可指定多模态模型。可用 `--env-file /path/to/.env` 读取本机配置。

```bash
python -m src.editorial.cli --article examples/editorial/sparse/article.txt --out outputs/review/sparse
python -m src.editorial.cli --article article.txt --edit-only --out outputs/review/copy
python -m src.editorial.cli --article article.txt --approved-copy outputs/review/copy/copy.json --out outputs/review/approved
```

`--asset ID=path.png` 可重复，用于提供独立的成品插画；`--draft-asset ID=path.png` 指定占位素材，实际使用后输出标为草稿。文章第一行是原题，每个非空行获得一个内部引用 ID。模型先观察六张参考联系表与素材选定整组美术方向，再改写发布标题、封面与内页。发布标题上限 20 个字符，超长交给编辑重写。`style.json`、`copy.json` 和 `spec.json` 分别保存风格、编辑稿与完整布局。普通运行冻结每轮模型编辑稿；需要人工先确认文字时使用上面的两步命令。

模型给每页编排内容组，指定组位置和宽度，组内元素按设计顺序自然换行。版式通过元素 ID 引用已确认文案。参考图仅用于美术判断，正文由 Chromium 和内嵌字体绘制。原文、风格和素材指纹存于 `input.json`。HTML、PNG、手机缩略图、联系表与 `dom.json` 均写入输出目录。打开 `index.html` 审稿。视觉模型收到真实 PNG、360px 缩略图、整组图、原文与布局；`qa.json` 记录逐页观察和具体问题。事实与文案问题回编辑；空间、层级和分组问题回设计。`--max-revisions` 默认允许两轮返工。达到上限时保留最近一次实际成图并标为待人工审稿（退出码 2）。已人工确认的文字如需更改，会停在人工审稿。执行异常保留已渲染的候选（退出码 1）。本入口不调用发布、数据库写入或小红书上传。

### 三篇回归稿

`task92/article.txt` 是签署文案预览中完整的文章正文（包括题目），另附短稿 `sparse` 及高密度原稿 `dense`。旧 revision 4 带占位的九张图仅用于对照。如需从主工作区恢复顺序，传入该 revision 的真实 `layout-index-*.html`。

```bash
python examples/editorial/task92/export_baseline.py /path/to/layout-index-HASH.html outputs/editorial-baselines/revision4
python -m examples.editorial.make_art --out outputs/editorial-art/commute.png
python examples/editorial/run_cases.py --art outputs/editorial-art/commute.png --old outputs/editorial-baselines/revision4 --out outputs/editorial-cases
python examples/editorial/task92/check.py outputs/editorial-cases/task92
```

第一条命令按原 HTML 顺序读图并核对 PNG 字节哈希。第二条仅生成一张无正文的用品插画，保留提示词和来源记录。三稿命令把稀疏稿以 2× 实际设备像素比导出，其余默认 1080×1440。`--case task92` 可只运行一稿。第三条需要真实模型服务；已有稿件可用下列命令离线重绘到新的目录。重绘会重验文字与图片绑定并生成浏览器证据，结果仍待人工审稿。

```bash
python -m src.editorial.replay outputs/editorial-cases/task92 --asset commute=outputs/editorial-art/commute.png --scale 2 --out outputs/review/task92-2x
python -m pytest -q tests/editorial
```

给重绘命令添加 `--review`，模型会检查这次导出的 PNG。如需定向改字，将文字元素 ID 和意见保存为 JSON，例如 `{"context_body":"请按原文保留工具可选的限定"}`，再添加 `--copy-feedback feedback.json`。编辑模型会读取原文、当前稿与截图，只修改点名的文字及其引用。程序用原布局生成一组新图，并重新执行浏览器检查与视觉评审。每次重绘均指定新的输出目录，旧稿可继续对照。

`task92/check.py` 对成图 HTML 与设计稿核对标题、文本顺序、③④分组和独立清单。事实改述与实际观感还需阅读原文和成图；浏览器文字检查使用实际 DOM、字体与像素证据，不提供独立 OCR 转录。运行时提示词位于 `src/editorial/prompts/v1/`。
