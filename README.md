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

待复核条目保留页码、原句和原因，方便回看原文，确认作者是否已调整预测。

单份 Markdown 和批量 CSV 都在每份报告内排序。先看有调整动作或旧值线索的句子，以及无文字页的提示，再看同时包含预测措辞、支持的指标和带单位数值的普通预测。每组按原文顺序排列。只有“盈利预测与估值”这样的标题或“业绩符合预期”这样的比较时，不再列入待复核。缺少调整线索、单位或已支持指标的片段可能被略过。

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

带文字层的 PDF 中，同一页左缘对齐的相邻正文行可恢复为一句。例如上一行以“从100亿元”结束、下一行以“上调至120亿元。”开头，引文会保留原来的分行和页码。对齐的双栏分别恢复断行。侧栏与正文错位导致版面顺序和文字顺序不一致时，工具会尝试按文字坐标、字号和行距恢复同栏正文。换页、空行、明显缩进变化、列表项和句末标点保留为边界。文字位置和宽度可能存在偏差，复杂版面请对照原页复核。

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

## 关联历史行情（可选）

默认离线，原有输出不变。选用以下一种方式，程序从首页前 300 个字符识别沪深 A 股代码与报告署期。推荐标题写成“示例公司（000001.SZ）”，另起一行写“报告日期：2025-08-31”。支持括号内的六位代码、独立代码行或“股票代码”等标签。署期支持独立的年月日或带日期标签的行。不会根据文件名猜日期。识别有歧义时保留研报结果并提示复核。

### 联网查询

在同一批次中只放适用同一基准的公司。例如分析汽车行业时，明确指定[中证全指汽车指数 931008](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/931008factsheet.pdf)。

```sh
PYTHONPATH=src python3 -m research_pipeline --industry 931008 inputs/auto/report.pdf
PYTHONPATH=src python3 -m research_pipeline --industry 931008 --csv inputs/auto/ -o outputs/auto.csv
```

仅 `--industry` 联网。向腾讯证券查询个股前复权日线，向中证指数公司查询指定指数收盘点位。请求包含证券或指数代码、日期范围等行情参数，不发送文件名或正文。查询署期前后各 50 个自然日，最晚取北京时间昨天。外部接口、历史复权值和可用时间范围可能变化。行业基准由使用者选择，工具不判断历史行业归属。

### 本地导入

用 `--market inputs/prices.csv` 替换 `--industry 931008`，适合离线复算或按股票指定不同行业基准。UTF-8 文件示例如下，数值为虚构数据。

```csv
股票代码,日期,前复权收盘,行业指数,指数收盘
000001,2025-08-28,80,931008,800
000001,2025-08-29,100,931008,1000
000001,2025-09-01,110,931008,1050
```

保留六位代码的前导零，每只股票固定一个指数。按行业指数每个交易日提供一行，停牌时个股收盘留空，仍填写指数点位。避免混用不同复权基准。重复日期、冲突的指数点位及无效价格会报错。若整日行情都缺失，本地文件无法自行发现，导入前请核对交易日历。

### 收益口径

- 以署期前最后一个行业交易日收盘为基准，分别向前和向后取 1、5、20 个交易日。前段从更早的收盘算到基准，后段从基准算到目标日。署期遇周末或休市顺延，开市当天计入后 1 日。署期不等于实际公开时间，不能区分盘前盘后。
- 区间收益为（止日收盘 ÷ 起日收盘 − 1）× 100%。超额收益为个股收益减同期行业收益，以百分点计，先相减再四舍五入到两位。前复权个股与价格指数的分红处理可能不同。结果只描述同期变化，不能归因为研报影响。
- 批量 CSV 在原有记录后按报告增加独立的“行情”或“行情待复核”行。每个完整窗口列出起止日、价格、指数和收益。停牌、缺价、交易日不足或接口失败会写明原因，收益留空，不按零处理。行情待复核不会改变原有研报读取退出码。

## 抽取的边界

1. 逐页、逐句查找中文修订表述。`.txt` 和 `.md` 保留换行边界。支持“从旧值上调至新值”“由旧值下调至新值”，也支持在新值后用括号注明旧值。例如“我们上调2027年归母净利润预测至10亿元（原为8亿元）。”会记录为从 8 亿元上调至 10 亿元，增加 2 亿元。比较的是同一份材料明确给出的旧预测和新预测，不会联网查前一份研报，也不会自行填旧值。
2. 同一指标的多个完整年度可按原文顺序拆分，支持“2027/2028年”“2027年、2028年”和“2027–2029年”。例如“我们上调2027/2028年归母净利润预测至10/13亿元（原为8/11亿元）。”会输出 2027 年从 8 调至 10 亿元、2028 年从 11 调至 13 亿元。每条记录都保留同一个页码和原句。新旧值各用一组数值和组末单位，两组单位须一致。
3. 先核对预测期间、指标、单位和调整方向。年度重复、年度与数值数量不一致、单位冲突、某年新旧值相同或某年的调整方向矛盾时，整句归入待复核。建议、仅供讨论的方案和传闻也归入待复核。
4. 结果用于定位证据，不替代阅读。**没有抽到修订，不等于作者没有修订**：跨页表格、未覆盖的写法或缺失的文本都可能让规则漏掉线索。程序也不核验作者预测是否属实，不计算市场一致预期，不给出买卖建议。

## 隐私、测试与许可

默认不向外部 API 发送原文或结果。输出里会有输入材料的原句；分享时请审阅**输出**本身，不要只检查输入文件。仓库默认忽略 PDF 及根目录的 `inputs/`、`outputs/`；这不是权限控制，也保护不了已被 Git 跟踪的文件。

运行测试：

```sh
python3 -m unittest discover -s tests -v
```

另可用[公开研报样本与验收步骤](tests/reports.md)在本地复查两种输出。常规测试使用虚构材料，无需下载研报。

这是独立编写的开源起步版，不是完整私有系统的镜像。仓库里的示例是为演示虚构的，不分发真实研报。[MIT 许可证](LICENSE)适用于本仓库新编写的代码及配套文档，不授予对使用者输入、第三方研报或其中摘录的转载权；第三方依赖按各自许可证使用。

### English overview

This Python CLI extracts explicitly stated forecast revisions from Chinese research text, with source sentences and page numbers in Markdown or batch CSV. Start with the [synthetic report](examples/fictional-report.txt) and [expected output](examples/expected.md). It works offline by default. Use `--market` for local daily closes or `--industry` to fetch historical A-share and benchmark prices online. Text mode uses the standard library. PDF extraction is optional. No OCR or investment recommendations.

When a sentence explicitly pairs annual forecasts for one metric with equally sized lists of old and new values, both outputs include one record per year with the original sentence and page number.
