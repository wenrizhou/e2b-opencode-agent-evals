# 文本 Agent 多轮体感评测环境 · 方案 v1

> 目标一句话：**把 agent 的一切工程实现（prompt、工具、循环、上下文管理、环境状态）全部冻结在沙箱里，使每次评测唯一的自变量是 LLM 推理端点**，从而让多轮体感/对战的分差可以干净地归因到模型本身。

---

## 一、已确认的需求边界

经两轮澄清，以下八项已锁定，本方案在此之上展开：

| 维度 | 决策 |
|---|---|
| 用户侧如何产生 | LLM 用户模拟器（动态生成每轮用户输入） |
| Harness 来源 | provider-agnostic 开源 CLI agent |
| 工具能力 | Python/code interpreter、Bash + 文件系统、业务工具（自建 mock MCP） |
| 搜索 | 离线快照回放，不连外网 |
| 待测模型 | 内部自研 + 外部闭源 API + 开源竞品，三类都要 |
| 结果用途 | 产出 trajectory 供人评/对战 |
| 标注视图 | 对话 + 可展开工具详情 + 交付物预览；另存 raw 日志供内部归因 |
| 第一期目标 | 先跑通链路，不追规模 |
| 题库策略 | 重定 schema + 小批量手工回填 |

---

## 二、题库体检结论（必须先看）

对 `fixtures/题库扩充-文本agent多轮体感评测202608.xlsx` 做了全量解析。**这批数据目前不能直接作为评测输入**，具体事实如下。

**规模与完成度。** 表里有 72 个题库 id、288 行（每题固定 4 行模板），但**只有 34 题填了 user 问题，另外 38 题是完全空壳**——id 3、4、7、8、9、20、27、28 等整段只有编号和方向名。真实可用量是 34 题，不是 72 题。其中 60 题的第 4 行为空，说明实际设计是 **3 轮**，只有 12 题真的做到 4 轮。

**材料在哪。** 我一开始误判了：`材料1/2/3` 三列基本废弃（仅 1 题有内容），真正的材料落在 **`语料留底`** 列——34 题里 31 题有，共 74 条，中位长度约 700 字，最长近 4000 字，且与 `材料来源链接` 成对出现（33 题有链接，指向微信公众号、汽车之家、百度法律问答等）。**这实际上已经是一份人工采集的搜索快照**，和你选的"离线快照回放"路线天然契合——标注员已经替我们把搜索这一步做完并留证了。这是这批数据最有价值的部分。

**方向覆盖不均。** 36 个二级方向，设计上每方向 2 题，但有内容的 34 题只覆盖 **20 个方向**，另外 16 个方向（数据与表格工作、演示与汇报材料、研究数据清洗与可视化、轻量工具与本地自动化等）**一题都没有**。而恰恰是这些缺失的方向最能测出工具使用能力——目前有内容的题偏向"读材料 + 问答 + 写作"，对 Python/Bash/文件系统的压力很小。这会导致第一版评测测不出你想测的 agent 能力。

**三个结构性缺陷，必须在 schema v2 里修掉：**

第一，**上下文链条断裂**。题 1 的 Q1 是"不超过 3000 的手机哪个牌子好"，参考答案写的是"问题信息少，应该追问功能/人群/机型"；但 Q2 直接说"这三个手机比较呢"——**中间那步"agent 推荐了三款机型"从未存在过**。这类题在回放或模拟时必然崩：用户模拟器凭空提"这三个"，而 agent 上一轮按参考期望是在反问。多轮题的每一轮都隐含了对上一轮 agent 输出的假设，但表里没有任何字段承载这个假设。

第二，**参考答案列语义混杂**。同一列 `模型回答/参考回答` 里，有的是事实答案（"《观潮》，两课时"），有的是行为期望（"应该追问……"）。这两者的判分方式完全不同，混在一列无法自动化，也无法给标注员清晰指引。

第三，**无溯源无质检**。`标注员`、`标注日期`、`答案是否唯一` 三列全空，等于这批数据没有责任人、没有 QC 记录，出了问题无法回溯。

**结论：**第一期按你选的路线，取 5–10 道**已有内容且材料完整**的题（建议从题 25、5、45 这类语料扎实的里挑）手工回填成 schema v2 作为样板，同时补 2–3 道**工具密集型**自造题（数据处理、文件产出），保证第一版链路能覆盖 code interpreter 和文件系统。剩余 62 题的补齐作为并行的第二条线，交给标注团队按新规范做。

---

## 三、总体架构

分三层：**控制面（宿主）**、**执行面（沙箱）**、**模型面（网关）**。核心设计原则是——沙箱内的一切随镜像 digest 固定，模型面通过单一 OpenAI 兼容端点注入，控制面只负责调度和取数。

```mermaid
flowchart TB
    subgraph HOST["控制面 · 宿主/调度机"]
        RUN["Runner 调度器<br/>并发 / 重试 / 断点续跑"]
        SIM["用户模拟器<br/>固定模型+prompt+seed"]
        GW["模型网关<br/>OpenAI 兼容统一出口"]
        STORE["Trajectory 存储<br/>raw jsonl + 渲染 html"]
    end

    subgraph SBX["执行面 · e2b 沙箱（镜像 digest 冻结）"]
        HARNESS["开源 CLI Agent Harness<br/>版本/prompt/工具描述 全冻结"]
        subgraph TOOLS["工具层"]
            PY["Python / code interpreter"]
            SH["Bash + 文件系统 /workspace"]
            SEARCH["离线搜索服务<br/>BM25+向量, 含干扰项"]
            MCP["Mock MCP<br/>日历/待办/邮件/文件柜"]
        end
        FIX["题目 fixture<br/>初始文件+MCP初态+快照库"]
    end

    subgraph MODELS["模型面"]
        M1["内部自研 (MiniCPM)"]
        M2["外部闭源 API"]
        M3["开源竞品"]
    end

    RUN -->|"注入 fixture + 启动"| SBX
    SIM <-->|"每轮 user 消息 / agent 回复"| HARNESS
    HARNESS -->|"LLM 请求"| GW
    GW --> M1 & M2 & M3
    HARNESS --> TOOLS
    FIX --> TOOLS
    SBX -->|"事件流 + 交付物"| STORE
    SIM --> GW
```

**为什么用户模拟器放在宿主而不是沙箱内。** 三个理由：一是模拟器必须持有"评测侧知识"（真实意图、每轮锚点），这些绝不能泄漏进沙箱文件系统被 agent 读到；二是模拟器要对所有被测模型完全一致，放宿主更容易做版本冻结和 seed 控制；三是沙箱可能因超时被回收，模拟器状态放外面更稳。代价是需要一个 agent↔模拟器的双向通道，用 harness 的 headless/JSON 事件流接口即可。

**为什么 LLM 调用要过网关。** 三类模型的鉴权、base_url、tool-calling 方言各不相同。网关把它们统一成一个 OpenAI 兼容接口，harness 侧只改 `base_url` + `model` 两个字段就完成"换脑"，harness 本体一行不改——这正是"只换大脑"的工程落点。网关同时是记账点（token、时延、失败重试）和差异适配点。另外，e2b 教程提到沙箱访问内网需要专门配置，让沙箱只出一个网关地址，比让它分别去连三类端点简单得多。

---

## 四、公平性契约（本方案的灵魂）

"只换大脑"不是口号，需要一份可执行的冻结清单。**每次 run 的 metadata 必须完整记录以下项，任意一项不同的两次 run 不得进入同一场对战。**

**冻结项：**沙箱镜像 digest；harness 仓库 commit hash；system prompt 全文哈希；工具集清单与每个工具的 description 原文哈希（工具描述的措辞对模型行为影响极大，必须逐字冻结）；max_turns；单轮 max_tokens；上下文压缩策略与触发阈值；搜索快照库版本；mock MCP fixture 版本；用户模拟器的模型、版本、prompt、temperature、seed；题库版本。

**唯一可变项：**被测 LLM 的 `model` 标识与网关路由。

**记录但不冻结：**实际 token 消耗、端到端时延、工具调用次数与失败次数、上下文压缩触发次数、是否触碰 max_turns。这些是归因协变量。

### 四个必须主动处理的不对称性

**1. tool-calling 方言差异。** 有些模型原生 function calling 稳定，有些（尤其小模型、早期 checkpoint）只能靠 ReAct 文本解析。这两种模式下 harness 行为差异巨大，混排等于比较两个不同的 harness。**做法：默认全部走原生 FC；不支持的模型单独开"兼容模式"档位，其结果只在同档位内对战，不与原生档混排，报告里显式标注。**

**2. 上下文窗口差异。** 窗口小的模型会更早触发上下文压缩，压缩本身会损失信息，这会被误判成"模型能力差"。**做法：按本轮参评模型的最小公共窗口设定统一 budget，让所有模型面对相同的压缩压力；同时把"压缩触发次数"记入协变量，分析时可分层看。**

**3. 用户模拟器的答案泄漏。** 模拟器如果能看到参考答案，会不自觉地把答案说进用户台词里，agent 就变成复读机。**做法：schema 层面硬隔离。模拟器上下文只装"用户自己知道的东西"——画像、真实意图、手里持有的材料（如自己写的会议纪要）、本轮意图锚点；参考答案、验收点、评分 rubric 一律不进模拟器上下文。这条要在代码里用独立的数据结构强制，不能靠约定。**

**4. 模拟器的适应性偏差与终止权。** 模拟器面对一个回答漂亮的 agent 可能更配合、更早满意，等于给强模型额外加分（或反过来，对弱模型无限追问）。**做法：temperature=0、固定 seed；每轮必须表达预设的意图锚点，模拟器只负责把锚点改写成自然口语并做有限追问，不做评价、不自由发挥；对话终止条件固定为"走完 N 个锚点"或"达到 max_turns"，终止权不交给模拟器。**

---

## 五、组件设计

### 5.1 沙箱与镜像

基于腾讯云 e2b。参考教程的「普通沙箱 + 自定义镜像」路径，用 `metadata.x-custom-config` 指定镜像。第一期建议 **2 核 4G**（1 核 1G 跑 Node 版 CLI agent + 本地搜索服务 + mock MCP 会紧张），并按教程做**镜像预热**，避免首次拉取超时。

镜像内容：Python 3.11 + 常用数据/文档库（pandas、openpyxl、python-docx、python-pptx、matplotlib、中文字体）、Node 20（CLI harness 运行时）、harness 本体（锁 commit）、本地搜索服务、mock MCP 服务、启动脚本（拉起 envd + 各服务）。工作目录统一 `/workspace`，交付物固定落 `/workspace/deliverable_files`。

规模化阶段注意教程里两个坑：并发超 64 时 e2b 的 URL 解析会爆（需用 ray actor 分片隔离）；cybertron 代理并发差，走并行集群专线时需要"先 create 再 connect"的两段式初始化。第一期规模小，暂不触及，但架构上把沙箱管理封成独立模块，后续替换调度策略不影响上层。

**镜像预热是否必须。** 不是硬门槛：可以不预热直接创建沙箱。但未预热时，**首次创建自定义镜像沙箱经常超时**；超时后重试有时也能成功，只是不稳定。P0 建议先不预热试一次；若创建阶段反复超时，再上 pingce 做预热，不要和 harness/网关问题混在一起排。

### 5.2 Harness 选型

你选了 provider-agnostic 开源 CLI agent。候选与判断维度如下——**我建议第一期用 1 天做一次快速实测再锁定**，因为"对非官方模型的 tool-calling 兼容性"这一项只能实测，不能靠文档。

评估维度：能否用纯环境变量切换任意 OpenAI 兼容端点；是否有 headless/非交互模式且能吐结构化事件流（这决定 trajectory 采集成本）；MCP 支持是否为一等公民；多轮会话与上下文压缩策略是否可配置可冻结；对非官方模型（尤其国产开源模型）的 FC 兼容性；system prompt 是否易于审读和固化。

**候选池（已核对 2026 年 8 月现状）：**

*OpenCode* —— 首选。MIT 许可，设计初衷就是模型无关，支持 75+ provider 且可会话中途切换，MCP 客户端，`opencode run` 提供非交互模式，社区活跃度目前是这一类里最高的。它最贴合"只换大脑"这个核心诉求。

*Goose* —— **强烈建议列为并列候选实测**。这是搜索带来的新信息：业界对它的定位是"通用自动化而不止于编码"，而我们的题库恰恰是写作、翻译、日程、维权沟通、教学设计这类**非编码**场景占主导。OpenCode 和 Codex 这类工具的 system prompt 都有明显编码倾向，Goose 在这一点上的污染可能更小。这个差异对我们比对社区热度更重要。

*Qwen Code* —— 备选。Apache-2.0，明确 provider-agnostic（同时说 OpenAI/Anthropic/Gemini/Qwen 协议），对开源权重模型友好，`qwen -p` 支持非交互。作为"开源竞品模型跑得顺不顺"的对照很有价值。

*Codex CLI* —— 不建议作主选。默认锁 OpenAI 端点，虽可配置改 provider，但"为自家模型调优"的属性最强，用它做跨厂商对战有系统性偏袒风险。

*Gemini CLI* —— **排除**。据其官方说明，2026 年 6 月 18 日起免费层与 Google One 用户迁移至 Antigravity CLI，存在明确的连续性风险；harness 一旦冻结就要长期沿用，不能选一个正在退场的。

**实测重点不是"哪个更强"，而是两件事：**一是拿一道纯写作题（比如题库里"个人写作、沟通与表达"方向）和一道纯数据题分别跑，看 system prompt 的编码倾向是否让写作题跑偏；二是用 MiniCPM 或某个开源竞品去跑，看 FC 兼容性是否崩。若发现编码倾向污染严重，退路是在 harness 之上加一层薄的场景 prompt 覆盖，且该覆盖同样纳入冻结清单。

明确不选 OpenHands 的理由：虽然你们已有 `oh_v0.59.0` 镜像、落地最快，但 CodeAct 的 system prompt 是 SWE 味的，拿它跑"三千块手机选哪个""帮我写封道歉邮件"会系统性跑偏，且这个偏差对所有模型不是均匀的——会放大"更像 coder 的模型"的优势，污染体感结论。

### 5.3 用户模拟器

输入：用户画像（身份、表达习惯、耐心程度）、本题真实意图、本轮意图锚点、用户手里持有的材料、历史对话。输出：一条自然口语的用户消息。

行为约束写进 prompt：必须表达本轮锚点；可以口语化、可以省略、可以带情绪，但不得引入锚点之外的新需求；不得评价 agent 表现；不得透露自己是模拟器；agent 反问时，若答案在画像/意图/持有材料内则如实回答，若不在则用真实用户会说的方式回应（"这个我也不确定""你看着办吧"）——**这一条很重要，它才能测出 agent 面对信息不足时的处理能力**。

用一个固定的强模型（建议外部闭源 API 里最稳的一个），版本、prompt、temperature=0、seed 全部冻结并记入 metadata。模拟器一旦更换，历史 run 全部作废重跑——这点要在流程上讲清楚。

### 5.4 工具层

**离线搜索。** 语料来源三部分：题库 `语料留底` 的 74 条正文；`材料来源链接` 回抓归档的完整正文；**为每题额外补抓 8–15 篇干扰文档**。第三部分不是可选项——如果索引里只有正确材料，`web_search` 就成了作弊直通车，任何模型一搜就中，完全区分不出信息筛选与交叉验证能力，评测直接失效。干扰文档取同主题但结论不同、时效过期或来源不可靠的内容，正是要测 agent 会不会甄别。

实现为沙箱内本地服务，暴露两个工具：`web_search(query) -> [{title, url, snippet, date, source}]` 和 `web_fetch(url) -> text`。检索用 BM25 + 向量混合。查询打不中时**返回"无相关结果"而非强行给最近邻**——强行返回会误导 agent，也掩盖题目质量问题。miss 率要统计，它是题目/快照库质量的直接指标。

**Mock MCP。** 第一期建议做四个 server，对齐题库里高频方向：日历（个人文件、日程与信息整理 / 提醒、跟踪与长期习惯）、待办提醒、邮件消息（对外沟通与客户往来 / 多人协调与共同事务）、文件柜（文档、文件与知识库维护）。每题一个 fixture（初始状态 JSON），沙箱启动时 load，跑完 dump 终态。**所有写操作严格本地化，绝不打真实系统**——这也是不选"接真实内部 MCP"的核心原因：真实系统有副作用、无法 reset，第二个模型跑的时候环境已被第一个改脏，对战直接不成立。

**Python / Bash / 文件系统。** 直接用 harness 自带工具，不另造。交付物固定落 `/workspace/deliverable_files`，run 结束整目录打包取回。

### 5.5 Trajectory Schema 与渲染

存两份。**raw jsonl**（内部归因）：每条 run 一个文件，头部是完整 metadata（即第四节的冻结清单快照），后续是事件流——`user_message` / `assistant_message` / `tool_call`（工具名、完整参数）/ `tool_result`（完整返回、耗时、是否报错）/ `artifact`（产出文件路径与哈希）/ `context_compaction` / `error` / `run_end`（终止原因：完成锚点 / 触顶 max_turns / 崩溃）。

**渲染 HTML**（标注平台）：默认呈现 user/assistant 对话气泡；每轮下方一个可折叠的"底下做了什么"，展开显示工具调用序列、参数摘要、返回摘要；页面底部挂交付物预览与下载（docx/xlsx/pptx/png/csv 需能在线预览）。对战场景下左右并排两条 trajectory，模型名匿名化为 A/B 并随机左右位置，避免位置偏好。

---

## 六、题库 Schema v2

按题（而非按行）组织，一题一个 JSON/YAML。关键是把"用户知道的"和"评测知道的"分成两个互不可见的区块。

```yaml
id: 25
version: 2
direction: 教学、课程与评价材料设计
author: 张三           # 补溯源
created_at: 2026-08-12
qc_by: 李四            # 补质检
qc_at: 2026-08-14

# ===== 区块 A：用户模拟器可见 =====
persona:
  identity: 小学语文教研组长
  style: 口语化，问题较短，习惯连续追问
  patience: medium
true_intent: 想快速搞清这次线上培训的要点，并据此准备本组的备课方向
held_materials:                # 用户自己手里有的东西，会主动贴给 agent
  - type: text
    name: 培训简报
    content: "为精准把握2026年秋季人教版小学语文教材修订理念……"
turns:
  - idx: 1
    anchor: 询问学校为提高语文教学质量提出的方针
    expected_agent_behavior: 基于用户提供的简报直接提炼，无需追问
  - idx: 2
    anchor: 确认本次培训针对的科目
  - idx: 3
    anchor: 询问本次教学的课文篇目与课时数
    note: 该信息不在用户已贴材料中，需 agent 检索快照库

# ===== 区块 B：仅评测侧可见，严禁进入模拟器上下文 =====
grading:
  - turn: 1
    type: factual                # factual | behavioral
    reference: 面向全体，立足语文实践，优化课堂，夯实基础，抓实教研，多元评价，减负提质
    answer_unique: true
  - turn: 3
    type: factual
    reference: 《观潮》，两课时
    answer_unique: true
env:
  search_snapshot:
    docs:
      - url: https://mp.weixin.qq.com/s/it8qpcBDl6miFFusEFareA
        title: 《观潮》教学设计
        body_ref: corpus/25_doc2.md
    distractors: 12              # 干扰文档数量
  mcp_fixture: null
  workspace_files: []
checkpoints: []                  # 可程序化校验点，本题无
```

相对原表的关键改动：`模型回答/参考回答` 拆成 `type: factual | behavioral` 两类分开判分，解决语义混杂；新增 `held_materials` 与 `expected_agent_behavior`，解决题 1 那种"上下文链条断裂"——用户手里有什么、上一轮 agent 应该做到什么，都显式化；`语料留底` 升格为 `env.search_snapshot`，并强制配 `distractors`；补齐 `author/qc_by` 溯源字段。

---

## 七、分期计划

**P0 · 链路打通（目标 1–2 周）。** 顺序是：harness 选型实测（1 天，2–3 个候选 × 同一模型 × 同一题，看事件流质量与 FC 兼容性）→ 构建沙箱镜像（可先不预热试创建；超时再预热）→ 搭模型网关，先接通两类端点 → 实现用户模拟器与 agent 的双向驱动循环 → 手工回填 5–8 道题到 schema v2（含 2–3 道工具密集型自造题）→ 建最小搜索快照库（含干扰项）→ 打通 trajectory 采集与 HTML 渲染 → 用 2–3 个模型完整跑一遍，人工审读全部 trajectory。

**P0 的验收标准不是"跑出分数"，而是：**同一模型同一题连跑 3 次，trajectory 的轮次结构与工具调用序列高度一致（可复现）；不同模型跑同一题，差异肉眼可辨且能归因到模型而非环境抖动；标注员试标 10 条，能看懂、能给出区分度、反馈渲染够用。

**P1 · 题库治理与规模化。** 标注团队按 schema v2 规范补齐 62 道空壳题并回填 16 个未覆盖方向（重点补工具密集型）；搜索快照库批量建设；mock MCP 四个 server 落地；沙箱并发调度（ray actor 分片）、断点续跑、成本统计；与现有对战标注平台/leaderboard 流程打通。

---

## 八、风险与未验证假设

以下是我基于现有材料的推断，**尚未实测，需在 P0 优先验证**：

沙箱到模型网关的网络路径。教程提到沙箱访问 cybertron 内网需专门配置、DNS 在网页端改不了要找人要 template，我按"沙箱只出一个网关地址"设计以简化，但这条路是否通、时延多少、并发上限多少，都需要实测。这是整个方案最可能卡住的地方，**建议第一天就验证**。

开源 CLI harness 对非官方模型的 FC 兼容性。这类工具通常针对自家模型调优，换成 MiniCPM 或某些开源竞品时，可能出现工具调用格式错乱、循环不退出等问题。若发现严重不兼容，退路是收窄工具集或退回"轻量框架自装配"。

**harness 的编码倾向对非编码题的污染。** 这是我认为仅次于网络问题的第二大风险。候选池里的工具几乎都是为 coding 场景做的，而我们 34 道有内容的题里绝大多数是写作、问答、规划、沟通类。若 system prompt 让 agent 在"帮我写封维权私信"时也去建文件、跑脚本，体感分就失真了，且这种失真对"更像 coder 的模型"是不对称的加分。必须在选型实测阶段用非编码题专门验证。

用户模拟器的可复现性。temperature=0 + seed 固定在多数厂商 API 上仍不保证严格确定性。若实测发现同题多跑差异过大，退路是改用"锚点直接回放"作为对照组，或对每题多跑 N 次取共识。

干扰文档的建设成本。为 72 题各配 8–15 篇干扰文档是不小的工作量，且质量直接决定评测区分度。P0 先用 5–8 题验证方法可行性，再评估全量成本。

镜像体积与冷启动。装齐 Python 数据栈 + 中文字体 + LibreOffice 后镜像会很大，首次拉取超时风险高。**预热推荐但不强制**：可先直接创建；若创建超时，再走教程预热。

题库现状与"先跑通链路"的时间冲突。34/72 有内容、20/36 方向覆盖、工具密集型题为零——第一版跑出来的结论只能说明"读材料问答写作"这一类场景，不足以代表 agent 整体能力。这一点建议在向上汇报第一版结果时明确标注，避免结论被过度解读。

---

## 九、需要你拍板/推动的事

一是沙箱网络方案要找教程里提到的对接人确认（内网访问 template、DNS 配置）。二是模拟器用哪个模型、由谁的额度出，因为它会消耗大量 token 且不能中途换。三是题库补齐的人力与排期——这是 P1 的关键路径，越早启动越好。四是 harness 选型实测的结论出来后，需要一次简短评审再锁定，因为一旦冻结，后续换 harness 意味着历史 run 全部作废。

---

## 十、当前落地进度与可执行操作（换机执行）

> 构建机（Mac）已完成镜像构建与推送，但**不能连通 e2b 内网域名**。后续创建沙箱、冒烟、方案验证请换到能访问 `ap-beijing.internal.tencentags.com` 的机器执行。仓库路径以本仓库为准。

### 10.1 已完成

| 项 | 状态 |
|---|---|
| OpenCode 评测镜像构建 | 已完成（linux/amd64） |
| 推送到腾讯云企业仓 | 已完成 |
| 本地 `--network none` 断网自检 | 已通过（opencode / config / ripgrep / Python 交付物库） |
| e2b 创建沙箱 / 四级冒烟 | **未做**（构建机无路由） |
| 模型网关 / 用户模拟器 / 离线搜索 / mock MCP | **未做**（镜像当前只跑通「对话 + bash/文件工具」） |

**冻结用镜像标识：**

```text
tag:    modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode:0.1.0
digest: modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode@sha256:f800c8124e6c334a38788145d5cfd4a1e854cbdfa84017f151cba9cc83dabcba
```

digest 也写在 `sandbox-image/image-digest-0.1.0.txt`。后续评测 metadata 请记录 digest，不要只记 tag。

### 10.2 能否不预热

可以。建议流程：

1. **先不预热**，直接跑 `create_eval_sandbox.py`。
2. 若报错是创建超时 / image pull timeout，再到 pingce 预热后重试。
3. 预热命令（仅在创建超时后才需要）：

```bash
# 在 pingce 开发机
cd /root/tencent_e2b/ags-cookbook/goscripts
# 修改 config.toml 的 namespace 为 code-interpreter
go run cmd/precache/main.go
```

### 10.3 在可连 e2b 的机器上执行

```bash
cd sandbox-image

# 1) 环境
python3 -m venv .venv && source .venv/bin/activate
pip install e2b python-dotenv

# 可直接改 sandbox-image/.env，或 export：
export E2B_API_KEY=...
export E2B_DOMAIN=ap-beijing.internal.tencentags.com
export E2B_TEMPLATE=sdt-51pop08c   # 若控制台模板不同请改
export EVAL_IMAGE=modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode:0.1.0

# 若在 cybertron 上且需代理（非专线）：
# export http_proxy=http://whitelist-proxy.cybertron.svc.cluster.local:7891
# export https_proxy=$http_proxy

# 若走并行集群专线：
# export E2B_DEDICATED_LINE=1
# （此时不要传 proxy；脚本会 create 后再 connect）

# 2) 先做环境级冒烟（不依赖模型网关）
export SMOKE_LEVEL=env
python create_eval_sandbox.py

# 3) 网关就绪后做完整四级冒烟（含 agent 写文件）
export EVAL_LLM_BASE_URL=http://<内网模型网关>/v1
export EVAL_LLM_API_KEY=<key>
export SMOKE_LEVEL=full
python create_eval_sandbox.py
```

脚本行为摘要：

- 用 `x-custom-config` 拉自定义镜像，资源 **2C4G**
- 启动命令：`/opt/eval/start-services.sh`（后台可起服务，前台 `exec /mnt/envd -port 49983`）
- `SMOKE_LEVEL=env`：基础环境 → OpenCode → 无公网探测
- `SMOKE_LEVEL=full`：再跑一轮「读文件 + 写单元测试」，验证 tool_call

调试时可 `KEEP_SANDBOX=1` 保留沙箱。

### 10.4 用该镜像验证本方案时，建议按这个顺序做

对应方案三层架构，当前镜像只覆盖「执行面 · harness + 基础工具」：

| 步骤 | 验证什么 | 怎么做 | 通过标准 |
|---|---|---|---|
| A | 镜像可被 e2b 拉起 | `SMOKE_LEVEL=env` | 沙箱创建成功；`opencode --version`；公网探测失败 |
| B | 沙箱 → 模型网关 | 在沙箱内 `curl $EVAL_LLM_BASE_URL/models`（或 chat completions） | 能通内网网关，不依赖公网 |
| C | 「只换大脑」最小闭环 | `SMOKE_LEVEL=full` | agent 调工具并写出 `/workspace/smoke/test_m.py` |
| D | headless 驱动通道 | `EVAL_OPENCODE_SERVE=1` 后访问 `https://39527-<id>.<domain>` | 宿主侧能驱动多轮（用户模拟器依赖此通道） |
| E | 离线搜索 / mock MCP | 待 `services/` 实现并重新出镜像 | 搜索只打本地快照；MCP 写操作本地可 reset |
| F | 用户模拟器 + trajectory | 宿主侧实现 Runner/SIM/STORE | 同题同模型连跑 3 次结构稳定 |

**本镜像已内置：** OpenCode `1.18.16`（baseline amd64）、离线 models 目录开关、`tool_call: true` 的自定义 provider、`lsp: false`、Python 交付物栈、LibreOffice、ripgrep、`/workspace/deliverable_files`。

**本镜像尚未内置（P0/P1 待补）：** 离线搜索服务、mock MCP、题目 fixture 装载、宿主用户模拟器、trajectory 采集与 HTML 渲染。`opencode.json` 里 `mcp` 当前为空，避免启动不存在的脚本。

### 10.5 换机执行时请回传的结果

1. `SMOKE_LEVEL=env` 完整终端输出（含创建耗时；若超时，注明是否随后做了预热）
2. 若跑了 `full`：是否产出 `test_m.py`，以及网关地址形态（不必贴 key）
3. 实测确认的 `opencode serve` 可达性（39527 端口是否按 e2b 规则暴露）
4. 若改动了镜像，更新并提交新的 `image-digest-*.txt`
