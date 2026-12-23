# Phase 2 · DHO804 说明书语料与检索

这个阶段把手册变成带出处的操作依据。当前 Agent 已使用本地 LlamaIndex 混合索引；原始 PDF 的解析和知识提取是语料维护工作，现场启动只需可读的索引和模型缓存。

## 两份知识输入如何配合

| 输入 | 本机现有内容 | 在规划中的作用 |
|---|---|---|
| `data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl` | 1,003 条抽取记录，含记录类型、名称、描述、业务字段及来源 | 找到组件、术语、参数和操作。抽取 ID 可能重复，索引为每条记录生成可区分的证据 ID。 |
| `data/index/DHO804/source_chunks.jsonl` | 235 个原文块，保留页码、文本、表格和元素引用 | 独立召回原文片段，用原文核实操作顺序、条件或表项。两类资料通过共有的 `source_refs` 建立关联。 |

第 1、234 页只有图片，保留在原文块文件中。其余 233 块的正文和表格切成 628 个检索片段，与 1,003 条结构化记录一同生成 **1,631 个索引节点**。设备外观、别名和状态辨识线索单独存放在 `visual_knowledge.yaml`，由观察器使用。

## 从 PDF 到原文块

1. [parse_manual.py](../scripts/manual/parse_manual.py) 运行 PyMuPDF 导出页面、文本和图片。加上 `--docling` 后，Docling 从同一 PDF 另行导出 `docling_document.json`、`document.md` 和 `docling_images/`。当前原文块直接读取 Docling JSON。`clean_manual.py` 可清理 PyMuPDF 产物，对这条链路的顺序没有影响。
2. [build_source_chunks.py](../scripts/manual/build_source_chunks.py) 从 `body.children` 递归展开标题、列表、图片等节点，按引用取得元素，以文档树为基础，对符合单栏特征的页面校正局部错序。若有独立的 `furniture` 树也会读取。用 `prov.page_no` 归页，用 `text` 取正文，空文本回退到 `orig`。表格按行号组织，图片保留路径、坐标框和原引用。页眉页脚也保留，以便核对已有引用。
3. 每个原文块只属于一页，默认正文上限为 5,000 字符。优先在元素边界分块，单个元素过长时各段共用它的引用。块内 `source_refs` 对应实际包含的元素。当前 234 页得到 235 块，第 5 页有两块。原文块和 PDF 页码不能按编号直接互推。
4. [extract_knowledge.py](../scripts/manual/extract_knowledge.py) 可按章节从原文块提取结构化知识。[enrich_knowledge_records.py](../scripts/manual/enrich_knowledge_records.py) 以 Docling 的 `#/texts/...` 等引用补全摘录、页码和媒体。仅重建当前原文块时可以保留已核对的结构化库。索引会再按约 380 字符切出检索片段，如 `source_00132:text:0`。分片编号只对当次语料有效。

### 旧库倒序的原因与验证范围

旧脚本按 `normalized_document.json` 的 `pages[].elements` 顺序拼接。旧归一化程序和中间文件均未在当前仓库中找到。用 Docling 每页文本的 `bbox.t` 做稳定升序排序，空文本用 `orig`，按页拼回旧块后能复现全部 234 页的文本（含两页无文本）。这份手册的 4,106 个文本框都使用左下角原点 `BOTTOMLEFT`，越靠上数值越大。第 46 页 5.1 标题的顶边约为 354.73，点击通道标签的说明约为 276.96，升序会先读说明。这个实验确认旧结果与错误排序完全一致，无法定位已丢失的具体源码行。

仅按文档树遍历也可能有局部错序。例如第 156 页“调节垂直档位”的后半句被放到了页尾。现在，若页宽已知、各元素坐标原点明确且一致、至少有两个正文框、存在宽度超过半页的正文框，且正文框之间没有上下重叠，按单栏处理。单栏从上向下稳定排序，同一高度沿用树顺序。其他页面保留树顺序，以免把并排的两栏交错拼接。这是版面判断的启发式方法，仍需抽查。

旧单栏 `normalized_document.json` 仅在同页坐标原点明确且一致时兼容，左下原点按 `-t` 排，左上原点按 `t` 排。多栏页应使用文档树。方向检查会忽略页眉、页脚、图题和公式。若同一原点下至少有 3 次明显的纵向变化（绝对值超过 1 个文档坐标单位），且至少 80% 向上，脚本在写入前报出疑似倒序页。坐标缺失或混用时不能靠该检查判断版面。短页、多栏、表格和图片内文字仍需抽查。

本次保留了原文块 ID 和对应页码、40 张表、628 张图及 4,774 个不同元素引用。已对照原 PDF 抽查第 46、131、148 页的标题与操作顺序。第 156 页“调节垂直档位”的两段文字也已接回。

使用可选的 `--pdf` 复核时，脚本调用 Poppler 的 `pdftotext -layout` 独立提取原 PDF，去空白后选出至少 8 个字符、在同页两份文本中都仅出现一次的标题、正文或列表项，比较同页相邻匹配项的先后顺序。当前手册对照结果如下。

| 构建方法 | 有可比文本的页数 | 相邻匹配项对数 | 与 PDF 提取顺序相反的对数 |
|---|---:|---:|---:|
| 旧原文块 | 202 | 1,520 | 1,519 |
| 仅按文档树遍历 | 202 | 1,520 | 10 |
| 文档树加单栏版面校正 | 202 | 1,520 | 0 |

其余 32 页没有足够可比项。该对照不验证公式、表格单元格、未匹配短句或模型抽取的知识。不同提取器对复杂版面的理解可能有差异，报告逆序时应查看实际页面。

## 从用户输入到 DeepSeek

1. [建库程序](../scripts/manual/build_rag_index.py) 把两份 JSONL 转成带章节、页码或来源标识的节点，持久化到 `data/index/DHO804/manual_rag/`。语料、章节配置或索引格式变化后重新运行建库命令。
2. [规划器](../planning/operation_planner.py) 保留用户原句。对需要拆分的指令先用一次独立的 DeepSeek 请求返回最多四项 `purpose` 和 `query`。为减少等待，当前将字母加数字的标识压缩计长，去空白后不超过七个字符且无明显连接词或分隔符的短句直接用原句检索。这个判断仅影响是否多发一次请求，短句同样可以主动补查。
3. [混合检索](../knowledge/retrieval/rag.py) 对原句和各需求分别运行。jieba 分词的 BM25 匹配原词，FastEmbed 加载 `BAAI/bge-small-zh-v1.5`，通过 LlamaIndex 向量索引找语义接近的片段。`QueryFusionRetriever(num_queries=1)` 对**每一组**内部的两路结果做 RRF 融合。各组共用本地索引，ROS Python 缺少检索依赖时将一批问题交给同一个虚拟环境子进程。
4. [分组选择](../knowledge/retrieval/grouped.py) 保留整句排名。对每个子查询，优先考虑同时命中记录与其来源页的结果，遇到同页多条记录时优先与查询同名的记录。按组轮流取不同 ID，初始最多八条。重合只是相关线索，抽取记录与来源页不能视为两份独立证明。
5. [章节回取](../knowledge/retrieval/sections.py) 在已有的 `sources.json` 上按阅读顺序建立编号小节与上级章节的关系。记录按 `source_refs` 回到原文，原文窗口直接回到所属块。保留至多两个直接来源块，每块最多 2,500 字符。结构化记录优先用与该页逐字重合的长片段定位，再尝试原名和摘录。还可带回所属小节开头、上级引言与后续正文，至多三段，每段最多 800 字符，遇到新标题停止该段。可核对的插图通过引用关联。章节关系在加载索引后按需计算，现有语料无需重做向量。
6. 模型看到完整目标、每组问题及证据 ID、去重后的原文、现场观察与工具能力。操作路径由模型结合这些信息补全。缺依据时按[补查协议](AGENT_PLANNING.md#主动补查的边界)一次提出多个问题，每轮最多增加三条证据，总计最多十四条。执行前仍需通过引用、工具及可验证条件检查。

**边界**　更换手册后请核对编号标题和跨页顺序。无可识别标题、无文字锚点或缺页时，不能保证还原完整小节。程序不跨缺失页拼接正文。表格或图片不一定能定位到具体小节。抽取摘要可能绑定同页相邻段落，需用原文核实，不能把召回当作操作依据已经充分。

## 日常使用：先看证据，再看计划

下列命令在项目根目录执行。首次建库的依赖和模型配置见 [README](../README.md)。已有兼容索引时，下面的离线预览不调用 DeepSeek 或设备。

~~~zsh
q='打开模拟通道CH3，并且测量其周期值'
.venv/bin/python scripts/search_knowledge.py "$q" --full --limit 3
.venv/bin/python scripts/plan_operation.py --groups "$q" --need '打开模拟通道' --need '测量周期'
.venv/bin/python scripts/plan_operation.py --evidence "$q" --need '打开模拟通道' --need '测量周期'
.venv/bin/python scripts/plan_operation.py --prompt "$q" --need '打开模拟通道' --need '测量周期'
~~~

`search_knowledge.py --full` 展示单次检索的完整来源记录和 `evidence_id`，可按 `--chapter` 或 `--type` 筛选。`plan_operation.py --groups` 展示各组入选证据 ID、直接命中页 `hit_pages` 和按小节额外回取的页码 `section_pages`。同一条证据可归属多个组，规划时只保留一份。`--evidence` 展示原始证据和上下文，`--prompt` 展示初始操作规划提示。没有 `--need` 或 `--auto-needs` 时只检索整句，便于做对照。

以上两项手动检索需求用于复现离线实验。可以核对第 46 页的通道开启说明、第 125 页的测量菜单入口、第 131 页的参数选择说明、第 132 页的水平参数和第 133 页的图 10.5。示例中的检索词、页码和操作路径均未写入运行逻辑。实际自动拆分的措辞和结果可能不同。DVM 和频率计也可能出现在候选中，应检查引用的功能范围与用户需求是否一致。

以下命令可能产生 DeepSeek API 费用，不会采集现场图像或驱动设备。

~~~zsh
.venv/bin/python scripts/plan_operation.py --groups --auto-needs "$q"
.venv/bin/python scripts/plan_operation.py --prompt --auto-needs "$q"
.venv/bin/python scripts/plan_operation.py "$q"
~~~

前两条各自按正式逻辑拆分需求，分别预览分组和规划提示。最后一条执行完整规划及必要补查。不同进程可能得到不同拆分，如需核对一次现场任务的真实输入，请查看该次的 [audit 记录](AGENT_PLANNING.md#如何检查一次运行)。

## 知识与执行的边界

操作依据来自手册，触控笔 click / 通用 select / 视觉 observe 是执行能力，不是固定设备流程。夹爪 rotate 暂未接入。规划器不再插入测量信源模板或通道反向状态前置条件；本地模式只输出观察预览。完整规则及可追溯日志见 [AGENT_PLANNING.md](AGENT_PLANNING.md)。

2026-12-15 核对并修正三条记录：测量门限信源、数学运算信源、CAN 解码信源。原先的 measurement_source_selection 实际属于测量门限设置，不能用它证明自动测量面板的操作路径。保留原有 PDF、原文块与其余知识，不重新解析全本手册；已同步合并库和对应分章档案并重建索引。其它记录仍需按原文核对。

第 10.2.2 节正文列出测量分类和点击操作，信源下拉框出现在图 10.4～10.6 中。[图注文件](../data/knowledge/DHO804/manual_figures.yaml) 记录了这三张图中的可见控件。更新图注后重启 Agent 即可，无需重建向量。图注通过原文元素引用关联，加载时核对图题和图片引用。只有命中关联页时才回取，不会给所有任务插入测量步骤。手册画面仅用于识别入口，实际可选项和当前信源由现场图像确认。

## 维护现有手册

在项目根目录执行下面的只读检查。它会从原始文档树重新生成预期结果，逐块比对已保存的 JSONL，再核对结构化记录引用及已有摘录。无需安装 Docling，也不会请求模型。下列命令加上了可选的原 PDF 对照。该选项需要系统命令 `pdftotext`（Ubuntu 的 `poppler-utils`）。

~~~zsh
.venv/bin/python scripts/manual/build_source_chunks.py --check --pdf data/manuals/DHO804/DHO804.pdf \
  --records data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl
~~~

如需从当前 Docling 导出重新生成正式原文块并刷新索引，执行下面的命令。生成器先写临时文件，回读通过后才替换目标。已有 Agent 进程需要重新启动或重新加载检索器，历史审计文件保留原样。

~~~zsh
.venv/bin/python scripts/manual/build_source_chunks.py --pdf data/manuals/DHO804/DHO804.pdf \
  --records data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl &&
.venv/bin/python scripts/manual/build_rag_index.py
~~~

正式建库脚本在本机有 Docling 原件时，会先比对各页正文及引用顺序，并核对结构化摘录。如部署环境仅有两份 JSONL，会提示跳过原件核对。修改正文或章节配置后需重新建库。仅重跑建库脚本不会修复错误的输入文件。

## 更换说明书 PDF

下面以同一设备的新版手册为例。先放入独立目录，避免在核对前覆盖现有语料。新型号还需适配设备名、抽取提示、正式索引路径与视觉知识。现有抽取提示和默认目录针对 DHO804。

### 1. 解析并验证候选原文块

将 `pdf` 换成新版文件路径。仅重新解析 PDF 需要 PyMuPDF 和 Docling，建议单独建解析环境，避免改变 Agent 的 RAG 依赖。已有解析环境时可直接用其 Python。

~~~zsh
pdf=/path/to/new-manual.pdf
stage=$(mktemp -d)
echo "$stage"
cp config/manual.yaml "$stage/manual.yaml"
python3 -m venv "$stage/parser"
"$stage/parser/bin/python" -m pip install -r requirements-phase2.txt PyYAML
"$stage/parser/bin/python" scripts/manual/parse_manual.py --docling \
  --pdf "$pdf" --output "$stage/parsed" --config "$stage/manual.yaml"
.venv/bin/python scripts/manual/build_source_chunks.py \
  --input "$stage/parsed/docling_document.json" --output "$stage/source_chunks.jsonl"
.venv/bin/python scripts/manual/build_source_chunks.py --check --pdf "$pdf" \
  --input "$stage/parsed/docling_document.json" --output "$stage/source_chunks.jsonl"
~~~

逐项对照 PDF、`$stage/parsed/document.md` 和 JSONL 的 `pages`、`text`。抽查前中后章节，至少包含一个编号操作列表、一个跨页小节和一个图表页。检查标题在步骤之前、编号递增、相邻小节没有混排。若 Docling 已经读错，先处理解析或版面问题。当前解析器关闭 OCR，扫描版需要先准备可用的文本层。跨页共用单个元素或树中存在失联引用时，脚本会报错并保留原文件。

### 2. 审核章节与结构化知识

按新 PDF 的实际页序更新候选 `$stage/manual.yaml` 的 `normalize_scope.chapters`。以下命令只查看分章情况。检查未分配页是否为封面、目录等预期内容。

~~~zsh
.venv/bin/python scripts/manual/extract_knowledge.py --dry-run \
  --input "$stage/source_chunks.jsonl" --config "$stage/manual.yaml" --output-dir "$stage/extracted"
~~~

核对后去掉 `--dry-run` 才会请求 DeepSeek。检查提取报告中的错误，保留人工审阅的修订，再用同一批 Docling 导出补全来源。下列命令依赖已经实际生成的分章文件。

~~~zsh
.venv/bin/python scripts/manual/enrich_knowledge_records.py \
  --docling "$stage/parsed/docling_document.json" --input-dir "$stage/extracted" \
  --pattern 'knowledge_chapter_*.jsonl' --output "$stage/knowledge_records.jsonl"
.venv/bin/python scripts/manual/build_source_chunks.py --check --pdf "$pdf" \
  --input "$stage/parsed/docling_document.json" --output "$stage/source_chunks.jsonl" \
  --records "$stage/knowledge_records.jsonl"
~~~

### 3. 切换正式语料

先备份旧版本，保留 PDF、解析产物、配置、结构化库、图注和原文块的对应关系。审核通过后，将候选 PDF、解析目录和章节配置放入项目正式路径。在正式路径重新运行原文块生成和来源补全，确保图片路径指向正式目录。补全时使用新一批分章文件和正式 Docling 文件，避免引用旧版 `chapter_results`。重新核对 `manual_figures.yaml` 的图号、图片、文字引用和块 ID。新旧 PDF 的同一引用编号可能对应不同内容。

最后执行上面的只读检查、索引构建和离线检索。核对关键任务的命中章节与实际原文，再启动交互 Agent。手册描述和现场行为有差异时分别记录，操作状态由 [Phase 3 的视觉验证](PHASE3_KNOWLEDGE_PERCEPTION.md) 确认。
