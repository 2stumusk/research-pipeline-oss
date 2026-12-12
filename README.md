# Research Pipeline OSS · 研报预测修订摘录

一篇研报说“上调了预测”，具体上调了什么、从多少调到多少、原文在哪一页？这个本地命令行工具从中文研报中摘出写明旧值和新值的预测修订。单份研报可生成带页码和原句的 Markdown，多份研报可汇总成一份 CSV。它记录的是**作者改了什么预测**，不是已经实现的业绩。

[看三页虚构原文](examples/fictional-report.txt) · [看生成结果](examples/expected.md)

## 先跑一遍：不装包，不联网

在仓库根目录运行以下命令。需要 Python 3.10 或更高版本；纯文本模式只用标准库，不需要账户或 API 密钥。可先用 `python3 --version` 核对；若它指向旧版本，请把下文的 `python3` 换成已安装的新版本命令（例如 `python3.12`）。

```sh
PYTHONPATH=src python3 -m research_pipeline examples/fictional-report.txt
PYTHONPATH=src python3 -m research_pipeline examples/fictional-report.txt | diff -u examples/expected.md -
```

第一行直接把报告打印到终端。第二行若无输出，表示结果与示例逐字相同。本例应看到 **3 页、2 条明确修订、4 条待复核**。每条修订都能按页码回到原句。

| 示例原句 | 如何读这个结果 |
| --- | --- |
| 第 1 页：2027年营业收入预测从100亿元上调至120亿元。 | 同一年度、同一指标，预测上调 20 亿元；不是收入已经增长 20 亿元。 |
| 第 3 页：2027年毛利率预测由30%下调至28%。 | 绝对变化是 −2 **个百分点**，不是 −2%。 |

第 2 页专门放了不能照算的句子。比如，旧值以金额计、新值却以百分比计，这不是能减出差额的两项。对照原文和结果可以看到，工具在哪里停下来让人复核。

### 对照明确修订和待复核

[这组虚构例句](examples/revision-context.txt) 都写的是同一年度、同一指标，以及从 8 亿元上调至 10 亿元。运行后应看到 **1 条明确修订、4 条待复核**。

```sh
PYTHONPATH=src python3 -m research_pipeline examples/revision-context.txt
```

| 原句开头 | 归类 |
| --- | --- |
| 我们将 | 明确修订 |
| 建议将 | 待复核 |
| 不建议将 | 待复核 |
| 仅供讨论的方案是将 | 待复核 |
| 市场传闻称 | 待复核 |

待复核条目保留页码、原句和原因。正在考虑的方案、被否决的调整和网传消息也需要回看原文。

## 用自己的材料

- **文本**：支持 UTF-8 的 `.txt` 和 `.md`。分隔两页请用实际换页字符（form feed，U+000C），不是字面上的 `\f`。没有换页字符的文本按一页处理，不能据此还原原 PDF 页码。
- **单份输出**默认打印 Markdown。若要保存，在命令末尾加 `-o outputs/demo.md`，并提前创建目录。工具只创建新文件。
- **PDF（可选）**：要处理带文本层的 PDF，可在单独的虚拟环境中安装 PDF 扩展。包安装可能需要联网；分析仍在本机进行。下面假设你已经把有权使用的材料存为 `inputs/report.pdf`。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[pdf]'
mkdir -p outputs
research-pipeline inputs/report.pdf -o outputs/report.md
```

本工具不做 OCR，不支持加密 PDF；遇到扫描页、复杂表格或栏位难以辨认的页面，请回看原页。页码从文件的第一页数起，不一定等于印刷页码。

带文字层的 PDF 中，同一页左缘对齐的相邻正文行可恢复为一句。例如上一行以“从100亿元”结束、下一行以“上调至120亿元。”开头，引文会保留原来的分行和页码。双栏页面的相邻行若都能清楚分出两栏，且右栏起点对齐，则每栏单独恢复断行。

有些研报的侧栏会打乱正文顺序。多栏版面和原文顺序无法对应，或版面提取失败时，工具会尝试按文字坐标恢复相邻正文行，核对左缘、字号和行距。换页、空行、明显缩进变化、列表项和句末标点仍会隔开句子。匹配时允许中文词内的单个空格，保留引文中的原始空格，不拼接隔开的数字。

### 批量汇总成 CSV

在仓库根目录运行以下命令，可将两个虚构示例汇总成一份 CSV。用已安装的命令处理自己的研报时，可以将多个文件、目录或两者混在同一次调用里。

```sh
mkdir -p outputs
PYTHONPATH=src python3 -m research_pipeline --csv examples/fictional-report.txt examples/revision-context.txt -o outputs/summary.csv
research-pipeline --csv inputs/ -o outputs/reports.csv
```

目录只扫描当前层的 `.txt`、`.md` 和 `.pdf`，重复指定同一文件时只处理一次。`-o` 需要指定尚不存在的输出文件。PDF 仍需安装上文的 PDF 扩展。

CSV 使用带 BOM 的 UTF-8。每条修订或待复核记录都带来源文件、页码、状态和原句。明确修订另有预测期间、指标、旧值、新值、差额和单位。待复核记录带原因。来源通常是相对于本批文件共同父目录的路径。可能被表格软件当作公式的来源和引文会加一个前置单引号。

无符合条件条目的文件标为「无命中」。读不了的文件标为「读取失败」并写明原因，其他文件的结果仍会保留在同一份 CSV 中。整批处理成功时退出码为 `0`，有读取失败时为 `2`。

## 抽取的边界

1. 逐页、逐句查找中文修订表述。`.txt` 和 `.md` 保留换行边界。支持“从旧值上调至新值”“由旧值下调至新值”，也支持在新值后用括号注明旧值。例如“我们上调2027年归母净利润预测至10亿元（原为8亿元）。”会记录为从 8 亿元上调至 10 亿元，增加 2 亿元。比较的是同一份材料明确给出的旧预测和新预测，不会联网查前一份研报，也不会自行填旧值。
2. 同一指标的多个完整年度可按原文顺序拆分，支持“2027/2028年”“2027年、2028年”和“2027–2029年”。例如“我们上调2027/2028年归母净利润预测至10/13亿元（原为8/11亿元）。”会输出 2027 年从 8 调至 10 亿元、2028 年从 11 调至 13 亿元。每条记录都保留同一个页码和原句。新旧值各用一组数值和组末单位，两组单位须一致。
3. 核对完整语境、预测期间、指标、单位和调整方向。支持“由于订单增长，我们上调……”这类带原因说明的明确动作，引文保留原因。建议、讨论方案、传闻、年度残缺或重复、年度与数值数量不一致、单位冲突、某年新旧值相同或调整方向矛盾时，整句归入待复核。
4. 单份报告和批量汇总都在每份材料内优先列出含调整动作的待复核项，以及带旧值线索的预测或指标。其后列出带已支持指标、数值和单位的其他预测。仅在标题、评级说明或免责声明中出现“预测”“预期”等字样不会单独触发复核。
5. 结果用于定位证据，不替代阅读。**没有抽到修订，不等于作者没有修订**。跨页表格、未覆盖的写法或缺失的文本都可能让规则漏掉线索。程序也不核验作者预测是否属实，不计算市场一致预期，不给出买卖建议。

## 隐私、测试与许可

默认不向外部 API 发送原文或结果。输出里会有输入材料的原句；分享时请审阅**输出**本身，不要只检查输入文件。仓库默认忽略 PDF 及根目录的 `inputs/`、`outputs/`；这不是权限控制，也保护不了已被 Git 跟踪的文件。

运行测试：

```sh
python3 -m unittest discover -s tests -v
```

这是独立编写的开源起步版，不是完整私有系统的镜像。仓库里的示例是为演示虚构的，不分发真实研报。[MIT 许可证](LICENSE)适用于本仓库新编写的代码及配套文档，不授予对使用者输入、第三方研报或其中摘录的转载权；第三方依赖按各自许可证使用。

### English overview

An offline Python CLI for extracting explicitly stated forecast revisions from Chinese research text. It produces a Markdown report for one input or a combined CSV for a batch, with source sentences and page references for human review. Start with the [synthetic report](examples/fictional-report.txt) and compare the [expected output](examples/expected.md). Text mode has no third-party dependencies; PDF text extraction is optional. No OCR, market data, or investment recommendations.

When a sentence explicitly pairs annual forecasts for one metric with equally sized lists of old and new values, both outputs include one record per year with the original sentence and page number. Within each report, review items mentioning a revision or an earlier value appear before other quantified forecasts.
