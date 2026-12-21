# 雏雁 · 可溯源的图谱问答

这是一个从零实现的小型 KAG 原型。Python 3.10 及以上即可运行。问答和纯文本建图使用标准库，PDF 导入另需 PyMuPDF。示例库含 13 个实体、16 条有向边和 13 段正文。模型负责根据证据写回答并做第二轮核对，程序负责查图、限制引用范围、拦截不合格输出。

## 先跑一次

在解压后的项目根目录（包含 guard 和 example）中执行

```powershell
python -m guard check
python -m guard serve
```

访问 [本机健康检查接口](http://127.0.0.1:8765/health)。这个项目只提供 JSON API 和命令行，接口联调请看[对接说明](api/对接说明.md)。按 Ctrl+C 停止服务。端口被占用时可加 `--port 8780`，以终端打印的地址为准。**默认完全离线**，只展示检索结果，不伪造模型答案。

| 试着问 | 可以观察到的行为 |
| --- | --- |
| 矩阵和特征值之间有什么关系？ | 沿“矩阵 → 向量组 → 特征值”找到两条先修边及相关正文。这是示例课程的学习顺序。 |
| 知识图谱和幻觉核查有什么联系？ | 经“图提示”连接两个实体，返回论文出处。 |
| 特征值怎么求？然后单独追问“它的先修课有哪些？” | 根据上一轮实体找出两个分支。 |
| 概率论需要先学什么？ | 领域未覆盖，不请求模型。 |
| 行列式是在哪一年提出的？ | 可能命中定义，但没有年份。在线时应拒答，用于检查模型是否乱补信息。 |

## 从资料自动建图

支持 UTF-8 TXT、Markdown 和文字版 PDF。解析 PDF 需要 `python -m pip install pymupdf`，扫描件请先做 OCR。批量接入时先用 `POST /build` 预览关系，再用 `POST /publish` 保存选中的关系。模型抽取需要后端开启 `--online` 且请求体中指定 `online: true`。请先确认文档可以发送到模型服务。

每次通过接口保存都会在启动服务的工作目录下生成独立的 `private/<编号>/`。服务重启后请在同一工作目录启动并通过 `X-Library` 指定编号，也可以用 `--kb` 直接指定目录。预览最多保留最近 4 份，30 分钟后失效。

### 命令行建图

可直接用项目内的[示例笔记](example/自动建图示例.md)验证。不指定 `--out` 只打印预览，加上 `--out` 则直接保存所有通过检查的候选，目标目录必须尚不存在。

```powershell
python -m guard build example/自动建图示例.md
python -m guard build example/自动建图示例.md --out private/course-v1
python -m guard check --kb private/course-v1
python -m guard ask "知识图谱和事实核查有什么关系？" --kb private/course-v1
python -m guard serve --kb private/course-v1 --online
```

多个文件可并排传入。下面的例子会调用模型，请先确认文档可发送至指定服务。

```powershell
python -m guard build notes.md chapter.pdf --online --max-blocks 24 --out private/course-v2
```

## 增量建图

使用 `--base` 指定要扩展的旧库。程序只对本次提供的资料做抽取，保留旧的实体、关系、正文编号和别名。新版本写入一个独立目录，原目录保持可用。

下面用[增量示例](example/增量示例.md)给默认库补充三条依据。第一条是旧关系的新出处，另外两条会延伸先修路径。

```powershell
# 预览。此时不写文件
python -m guard build example/增量示例.md --base example

# 生成完整的新版本，目标目录必须尚不存在
python -m guard build example/增量示例.md --base example --out private/course-next
python -m guard check --kb private/course-next
python -m guard ask "特征值与算法实验有什么关系？" --kb private/course-next

# 对刚生成的版本重复导入，预览应显示 skipped_blocks 为 1，edges 为空
python -m guard build example/增量示例.md --base private/course-next
```

预期结果为 15 个实体、18 条关系。原有的 G8 获得一条可核对的原句。跨版本路径为 G12、G17、G18，对应“特征值 → 二次型 → 最优化 → 算法实验”。若要继续增加资料，将最新目录作为下一次的 `--base`。通过 HTTP 接口操作时，预览请求带 `X-Library: default` 或已有库编号，保存后使用返回的新编号。详见[接口增量示例](api/对接说明.md)。

### 合并规则

| 情形 | 处理方式 |
| --- | --- |
| 已完成的段落再次出现 | 根据文件名、页码和分段位置、文本、抽取方式及模型名称计算指纹。匹配时跳过抽取，在线预算只计算需要处理的段落。只选择了部分候选的段落，下次仍可补录。 |
| 同一关系有新依据 | 按有向的头实体、关系、尾实体合并，原编号保持不变。相同位置的相同引文只保存一次，不同出处的引文可共存。旧手工边首次获得原句时，原标注存入 `original_source`。 |
| 旧版库没有段落指纹 | 仍能加载。首次追加按三元组、出处和引文去重。已有唯一别名、全半角、大小写和连续空白可归一，歧义别名需先改用全称。 |
| 新关系与旧关系组成先修环 | 发布失败，原库不变。接口可在预览有效期内改选关系后再次提交。 |
| 没有新关系或新出处 | CLI 不创建新目录。接口可直接沿用原编号。 |

这是追加式版本管理。**修改或删除源文档不会自动撤销旧事实。** 订正错误时需审校旧图或从已修正的资料重建。同一旧库上同时发布的两个增量会得到两个独立版本。抽取按增量执行，发布时仍会对合并后的全图做验证、生成完整 JSON 并重建内存索引。每个版本的 `report.json` 记录父库和本次变化，`schema.json` 中的 `processed_blocks` 用于后续跳过未变化的段落。

### 证据如何进入图谱

| 阶段 | 实现 |
| --- | --- |
| [解析和切分](guard/documents.py) | 每批最多 20 份文件、20 MiB、50 万字符，单份 PDF 最多 300 页。按页保留来源，每段至多 1200 字符。PDF 的“原句”以提取后整理过换行的文本为准。 |
| [候选抽取](guard/extract.py) | 本地规则识别明确的中英文陈述，例如“学习乙前需要先掌握甲”会得到“甲 → 先修 → 乙”。支持包含、先修、用于、采用、依赖、属于类别、位于、研发、提出等。复杂句、表格、跨段指代、简称和同义词可能漏提或误判。 |
| [模型抽取](guard/extract.py) | 开启后改用模型。程序检查关系白名单、实体在引文中的出现情况、引文是否为原文连续子串等。再单独请求同一模型复核方向和语义，拒绝不合格候选。每段最多 2 次请求、24 条候选。在线默认最多 24 段，超出会在第一笔请求前停止，CLI 可用 `--max-blocks` 调整。 |
| [增量合并](guard/incremental.py) | 按来源和段落指纹跳过已完成的抽取，分配新正文 ID，识别补充依据与新增关系，生成变化统计。 |
| [生成与持久化](guard/builder.py) | 合并全半角、大小写和空白差异，保留重复三元组的所有出处。只收录入选边对应的原句，同一句列出多个对象时保留完整句子。每次限制 3000 条候选关系。写入临时目录并重新加载验证后再发布。 |
| [知识库接口](guard/libraries.py) | `POST /build` 接收 `files` 数组（每个对象包含文件名 `name`、Base64 数据 `content`）及布尔值 `online`。返回预览及 `draft`。使用 `POST /publish` 提交 `draft` 和从 0 起的 `selected` 索引数组。读取新库时在 `/health`、`/chat` 请求头传入 `X-Library`，值为保存后返回的 `library`。 |

生成目录含 `schema.json`（有向三元组，含支持原句和正文编号）、`chunks.json`（正文摘录、实体、文件名和位置）、`report.json`（方法、数量和警告）。问答时每条自动生成的边直接展示首条原句，其他出处在该边的 `supports` 数组中。段落编号是程序的切块顺序。请保留原始文件以便复查。没有提取到关系的段落不会进入问答库。

## 连接自己的模型

```powershell
python -m guard serve --online
```

在交互式终端依次输入 **服务根地址、模型名、API Key**。密钥输入时不回显，不写入文件，客户端不接触密钥。地址填写服务商提供的版本根路径，例如 `https://example.org/v1`（占位示例），程序自动附加 `/chat/completions`。支持采用 Chat Completions 消息格式、返回 `choices[0].message.content` 且能遵循 JSON 指令的模型。远程服务要求 HTTPS。本机可使用 `http://127.0.0.1:端口/v1`，无需认证时密钥留空。

也可预先在进程环境中配置 `KAG_BASE_URL`、`KAG_MODEL`、`KAG_API_KEY`，便于其他程序启动。程序不读取旧版的密钥文件，不改系统代理。请确认模型服务地址可信，并确认资料允许外发。在线请求包含用户问题、关联实体、证据正文及出处，核验时还包含草稿。**一般成功回答会调用两次模型**，可能产生费用。检索失败调用零次，第一次返回空答案或非法引用就提前结束。

其他入口

```powershell
python -m guard chat --online
python -m guard ask "特征值之前需要先学什么？" --json
python -m guard ask "RAG 是什么？" --online
```

命令行对话支持 `/reset` 和 `/quit`。API 和命令行只继承上一轮唯一明确的实体，短追问需带“它”“这章”等指代。不会把旧回答回灌为事实。

## 底层架构

```mermaid
flowchart TD
    A[schema.json 有向三元组] --> B[图的入边和出边索引]
    C[chunks.json 正文与出处] --> D[节点和正文的双向索引]
    A --> E[BM25 倒排索引]
    C --> E
    F[问题和上一轮实体] --> G[实体消歧与问题分类]
    G --> H[多跳检索与正文排序]
    B --> H
    D --> H
    E --> H
    H -->|证据不足| I[拒答或请求澄清]
    H -->|离线| J[展示证据和来源]
    H -->|在线| K[模型按句生成带引用的草稿]
    K --> L[程序检查引用与路径覆盖]
    L -->|通过| M[第二次模型请求检查事实支持与相关性]
    L -->|失败| I
    M -->|失败| I
    M -->|通过| N[组装最终答案和出处]
```

| 模块 | 主要行为 |
| --- | --- |
| [knowledge.py](guard/knowledge.py) | 加载时检查关系白名单、先修环、重复记录、孤立正文和来源。构造有向多关系邻接表，中文二字组和英文词建 BM25 倒排索引。 |
| [retrieval.py](guard/retrieval.py) | 最长别名匹配，同名则请求消歧。关系题在两个方向分别做有向 BFS，保留实际方向，返回一条最短路径。先修题反向分层找多个分支。默认最多 4 跳、8 条证据。无实体时按词项重叠率保守回退到正文搜索。 |
| [engine.py](guard/engine.py) | 模型只提交逐句文本和引用数组。程序检查 ID 属于本次召回、必需边是否引全、内容题是否有正文。再发起独立请求核对每句支持情况和整体相关性。只要一项失败就隐藏整份草稿。 |
| [model.py](guard/model.py) | 统一模型调用接口。默认实现含超时、响应大小限制、禁用重定向和错误脱敏。若换成其他协议，实现 `ask(system, payload) -> dict` 后传给 Engine。 |
| [server.py](guard/server.py) | 仅绑定回环地址，提供本机 JSON API，使用 --allow-origin 显式放行开发来源。无持久聊天记录，无多用户鉴权，不适合直接暴露到公网。 |

### 与参考论文的对应关系

- Pan 等，*Large Language Models and Knowledge Graphs: Opportunities and Challenges*，§4.4.2–4.4.3，PDF 第 17–19 页。参考其中对黑盒模型知识注入、可追溯提示和混合检索的讨论。项目把这部分实现成“关系路径 + 文本出处”。
- Jin 等，*Large Language Models on Graphs: A Comprehensive Survey*，§IV-C、§V-A1，PDF 第 7–8 页，图 3(a)。参考其中的外部算法推理及规则式 Graph as Sequence。图遍历由 Python 负责，局部图按有向边序列输入模型。
- 三元组格式、问答规则和两次请求的核验方式是本项目的工程选择。这里没有训练 GNN、修改模型权重或复现某个完整 KAG 框架。示例中的论文内容是中文整理，线性代数笔记和先修安排为演示自拟。

## 换成自己的知识库

复制 [example](example) 到 `private/mykb`，维护两个 UTF-8 JSON 文件。也可直接指定旧版 kag-demo 中同时含有 schema.json 和 chunks.json 的目录。启动时构建内存索引，修改后重新启动。

```powershell
python -m guard check --kb private/mykb
python -m guard serve --kb private/mykb --online
```

[schema.json](example/schema.json) 的最小示例

```json
{
  "relation_types": ["先修"],
  "aliases": {"矩阵": ["Matrix"]},
  "data": [
    {"head":"矩阵", "relation":"先修", "tail":"向量组", "source":"本课程教学计划，第 2 页"}
  ]
}
```

[chunks.json](example/chunks.json) 的最小示例

```json
[
  {"id":"c01","node":"矩阵","text":"矩阵是由元素按行列排列的矩形数组。","source":"自编课堂笔记，第 1 节"},
  {"id":"c02","node":"向量组","text":"若干向量组成向量组。","source":"自编课堂笔记，第 2 节"}
]
```

- 三元组方向由数据决定。先修边 A → B 表示先学 A，再学 B。自定义关系可直接声明。关系词若未在问题中出现，可通过“甲与乙有何联系”查询路径。
- 一段正文关联多个实体时，用 `"nodes":["甲","乙"]` 替换 `node`。每段不超过 2000 字，ID 唯一，来源应能定位到文件及页码。图谱边 ID 按文件顺序生成 G1、G2 等，调整顺序后需同步更新评估题。
- 旧版边未写来源时只标注 schema 中的序号。待校对的草稿仍会保留原来源标记。正式实验前请先人工审校三元组和正文。自动建图检查出处和结构，无法保证原文事实或抽取语义正确。

## API 联调

详见[对接说明](api/对接说明.md)、[OpenAPI 定义](api/openapi.json)和[模拟数据](api/examples.json)。

`GET /health` 返回在线模式开关、节点数与证据数，未探测上游模型。向 `POST /chat` 发送 UTF-8 JSON，第一次可省略 focus，追问把上一轮返回的 focus 原样传回。

```powershell
$body = @{question = '特征值有哪些先修课？'} | ConvertTo-Json
Invoke-RestMethod -Uri 'http://127.0.0.1:8765/chat' -Method Post -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body))
```

返回字段包括 `status`、`answer`、`claims`、`evidence`、`required`、`nodes`、`intent`、`focus` 和 `mode`。其中 evidence 是所有候选资料，claims 中的 ids 是实际使用的引用。前端只应将 `answered` 当作模型回答。其他状态包括离线展示 `evidence_only`、证据不足 `insufficient`、核验未通过 `rejected` 和服务异常 `model_error`（HTTP 502）。非法输入返回 4xx。

## 测试与实验

```powershell
python -m unittest discover -s tests -v
python evaluate.py
```

测试覆盖旧版格式、多分支、别名冲突、方向、缺证、错误引用、漏引、核验失败，以及本地接口到模拟模型网关的两次 HTTP 请求。测试不使用付费服务。

[20 道自编题](example/cases.json)按题标注可接受的证据 ID 组合，满足任意一组即算命中。两组都能读取相同的 16 条边和 13 段正文，最多取 8 条。基线将边当作普通字符串做 BM25 排序，混合方案还使用别名和图遍历。运行 [evaluate.py](evaluate.py) 可查看逐题输出。

| 检索指标 | BM25 | 图谱混合 |
| --- | ---: | ---: |
| 正文题找到完整证据 | 7/8 | 7/8 |
| 单跳题找到完整证据 | 4/4 | 4/4 |
| 多跳题找到完整证据 | 2/4 | 4/4 |
| 无答案题返回空证据 | 2/4 | 3/4 |

**这些数值仅反映小样本检索表现。** 两组各漏了一道不同的正文题。BM25 没有识别 RAG 缩写，混合检索的保守阈值漏掉了“哪些内容提到齐次多项式”。两组都会为不在库中的提出年份召回行列式定义。空检索率和最终拒答率应分开统计。

要评估模型幻觉变化，建议冻结资料版本，准备未参与开发的新题，分别运行裸模型、仅文本检索、图谱混合检索、图谱混合加核验四组。固定模型及参数，由人工对照原文盲审。分别报告无依据事实占全部事实的比例、可答题正确率、无答案题正确拒答率、平均延迟和费用，防止用过度拒答换取表面改善。第二轮使用同一个模型，可能重复第一轮错误。引用合法也不能保证事实本身正确。
