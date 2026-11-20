#!/usr/bin/env python3
"""Build file-oriented Chinese personal-life and education harness tasks."""

from __future__ import annotations

import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "data" / "03_workspace_tasks"
OUTPUT = OUTPUT_DIR / "tool_use_data_personal_education_workspace_tasks_zh.jsonl"


TASKS = [
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_personal_photo_portfolio_502_zh",
        "workspace_files": [
            {
                "path": "照片元数据.csv",
                "content": (
                    "filename,path,location,capture_date,rating,status,description\n"
                    "n_antucket_dunes_01.jpg,照片/Nantucket/n_antucket_dunes_01.jpg,Nantucket Beach,2025-05-14,5,final,清晨沙丘与海草\n"
                    "nantucket_harbor_02.jpg,照片/Nantucket/nantucket_harbor_02.jpg,Nantucket Beach,2025-06-02,4,draft,港口蓝调时刻\n"
                    "marblehead_lighthouse_01.jpg,照片/Marblehead/marblehead_lighthouse_01.jpg,Marblehead,2025-04-21,5,final,灯塔与低云\n"
                    "marblehead_harbor_02.jpg,照片/Marblehead/marblehead_harbor_02.jpg,Marblehead,2025-07-08,3,draft,帆船与码头\n"
                    "cape_cod_dunes_01.jpg,照片/Cape_Cod/cape_cod_dunes_01.jpg,Cape Cod,2025-03-17,4,final,冬末沙丘纹理\n"
                    "cape_cod_boardwalk_02.jpg,照片/Cape_Cod/cape_cod_boardwalk_02.jpg,Cape Cod,2025-08-11,5,final,木栈道日落\n"
                ),
            },
            {
                "path": "照片/Nantucket/n_antucket_dunes_01.jpg",
                "content": "占位照片文件：Nantucket dunes 01；请以照片元数据.csv 为准。\n",
            },
            {
                "path": "照片/Nantucket/nantucket_harbor_02.jpg",
                "content": "占位照片文件：Nantucket harbor 02；请以照片元数据.csv 为准。\n",
            },
            {
                "path": "照片/Marblehead/marblehead_lighthouse_01.jpg",
                "content": "占位照片文件：Marblehead lighthouse 01；请以照片元数据.csv 为准。\n",
            },
            {
                "path": "照片/Marblehead/marblehead_harbor_02.jpg",
                "content": "占位照片文件：Marblehead harbor 02；请以照片元数据.csv 为准。\n",
            },
            {
                "path": "照片/Cape_Cod/cape_cod_dunes_01.jpg",
                "content": "占位照片文件：Cape Cod dunes 01；请以照片元数据.csv 为准。\n",
            },
            {
                "path": "照片/Cape_Cod/cape_cod_boardwalk_02.jpg",
                "content": "占位照片文件：Cape Cod boardwalk 02；请以照片元数据.csv 为准。\n",
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "我正在整理马萨诸塞海岸风光摄影作品集。请先检查工作区中的“照片”目录和“照片元数据.csv”，确认元数据里列出的图片都实际存在，并按照拍摄日期从早到晚列出。先不要生成最终作品集。",
            },
            {
                "idx": 2,
                "user_message": "接下来请按 Nantucket Beach、Marblehead 和 Cape Cod 分组。Nantucket 目录里有一个以“n_antucket”开头的错误文件名，请把它改成“nantucket”开头，并同步更新元数据 CSV 中的文件名和路径。不要改动其他图片。",
            },
            {
                "idx": 3,
                "user_message": "请创建“输出/马萨诸塞海岸摄影作品集.md”。报告中要按地点列出图片的相对链接、拍摄日期、评分、状态和说明；先展示 Nantucket，再并排式地比较 Marblehead 与 Cape Cod，并根据评分和完成状态说明哪些照片适合优先入选。",
            },
        ],
        "expected_artifacts": [
            "照片/Nantucket/nantucket_dunes_01.jpg",
            "输出/马萨诸塞海岸摄影作品集.md",
        ],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_personal_church_picnic_budget_1941_zh",
        "workspace_files": [
            {
                "path": "教会野餐/野餐收据.csv",
                "content": (
                    "date,item,category,amount_usd\n"
                    "2023-08-15,拔河绳,器材,25.50\n"
                    "2023-08-16,气球和桌布,装饰,14.75\n"
                    "2023-08-16,汉堡和汽水,食品,38.99\n"
                    "2023-08-14,蓝丝带,奖品,9.20\n"
                    "2023-08-14,奖杯,奖品,29.50\n"
                ),
            },
            {
                "path": "教会野餐/预算说明.md",
                "content": (
                    "# 年度教会野餐预算\n\n"
                    "- 活动总预算：120.00 美元\n"
                    "- 奖品分类预算：45.00 美元\n"
                    "- 汇总提交时间：周二上午 9:00 前\n"
                    "- 汇总需要按分类列出金额，并明确是否超出两项预算。\n"
                ),
            },
            {
                "path": "教会野餐/收据核对清单.txt",
                "content": "应有收据数量：5\n分类：器材、装饰、食品、奖品\n",
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "我第一次负责教会年度野餐，收据和预算资料都放在“教会野餐”目录里。请先读取这些文件，核对收据数量、字段和分类是否完整，并指出任何明显重复或缺失。先不要写最终汇总。",
            },
            {
                "idx": 2,
                "user_message": "请用本地计算重新核对每个分类的小计、全部支出和奖品支出，并分别判断是否超过活动总预算和奖品分类预算。无论结果是否超支，都请如实报告，不要预设结论。",
            },
            {
                "idx": 3,
                "user_message": "现在请生成“输出/教会野餐费用汇总.md”，包含逐项明细、分类小计、两项预算的剩余或超支金额，以及一段写给牧师的友好说明，方便我周二上午提交。",
            },
        ],
        "expected_artifacts": ["输出/教会野餐费用汇总.md"],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_personal_design_asset_inventory_110071_zh",
        "workspace_files": [
            {
                "path": "Documents/DesertDisplays/Saguaro_Window_Final.psd",
                "content": "PSD_PLACEHOLDER_WINDOW_DISPLAY_" + "W" * 240,
            },
            {
                "path": "Documents/DesertDisplays/Shelf_Talker_Spring.psd",
                "content": "PSD_PLACEHOLDER_SHELF_" + "S" * 60,
            },
            {
                "path": "Documents/SonoranMerch/Sonoran_Endcap_v2.psd",
                "content": "PSD_PLACEHOLDER_ENDCAP_" + "E" * 140,
            },
            {
                "path": "Downloads/TucsonArtScene/mural_palette.ase",
                "content": "ASE_PLACEHOLDER_MURAL_PALETTE\n",
            },
            {
                "path": "Downloads/TucsonArtScene/gallery_notes.txt",
                "content": "社区艺术活动补充元素：沙漠色板、壁画参考、展架材质。\n",
            },
            {
                "path": "资产修改记录.csv",
                "content": (
                    "path,modified_at,size_bytes\n"
                    "Documents/DesertDisplays/Saguaro_Window_Final.psd,2025-08-02T16:20:00,270\n"
                    "Documents/DesertDisplays/Shelf_Talker_Spring.psd,2025-06-18T09:10:00,82\n"
                    "Documents/SonoranMerch/Sonoran_Endcap_v2.psd,2025-07-25T14:05:00,163\n"
                    "Downloads/TucsonArtScene/mural_palette.ase,2025-08-04T11:30:00,29\n"
                    "Downloads/TucsonArtScene/gallery_notes.txt,2025-08-04T11:45:00,75\n"
                ),
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "我找不到最近商店陈列项目使用的 PSD 文件。请先在工作区的 Documents 目录中递归查找所有 .psd 文件，列出相对路径；不要凭文件名之外的信息猜测用途。",
            },
            {
                "idx": 2,
                "user_message": "请重点检查 Documents/DesertDisplays 和 Documents/SonoranMerch，把找到的 PSD 按实际文件大小从大到小排列，并根据文件名区分橱窗陈列、端架和货架小标设计。",
            },
            {
                "idx": 3,
                "user_message": "再检查 Downloads/TucsonArtScene 中的补充素材，并结合“资产修改记录.csv”按记录的修改时间排序。最后生成“输出/设计资产盘点.md”，分别列出 PSD 主设计文件和补充素材，并标出最新版本候选。",
            },
        ],
        "expected_artifacts": ["输出/设计资产盘点.md"],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_personal_community_workshop_themes_4243_zh",
        "workspace_files": [
            {
                "path": "社区工作坊/反馈_01.txt",
                "content": "很喜欢木雕实作演示。Tyler 讲到托莱多旧汽车工厂时，我第一次意识到这些工艺和地方历史联系这么紧密。希望增加木工与本地地标结合的课程。\n",
            },
            {
                "path": "社区工作坊/反馈_02.txt",
                "content": "玻璃厂木模的故事最吸引我。下次能否展示锯、刨和旧夹具，并说明工人如何把工厂技巧带回社区工具棚？\n",
            },
            {
                "path": "社区工作坊/历史资料_锯木厂.md",
                "content": "1920 年代，托莱多河岸的蒸汽锯木厂开始重复利用工厂废木。铁路方便了木料运输，工人下班后会交流家具制作技巧。\n",
            },
            {
                "path": "社区工作坊/历史资料_玻璃厂.md",
                "content": "Libbey Glass 的工人使用木模塑造玻璃制品。部分木模夹具和量规后来被带入社区工坊，用于小型修复和教学。\n",
            },
            {
                "path": "社区工作坊/成员笔记.txt",
                "content": "祖父在 Libbey Glass 工作，教我制作玻璃铸造木模。建议围绕河岸、铁路、汽车厂和玻璃厂设计一条工艺记忆路线。\n",
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "“社区工作坊”目录里有反馈、历史资料和成员笔记。请先找出所有文本或 Markdown 文件，阅读后给出初步主题清单，并注明每个主题出现在哪些文件中。",
            },
            {
                "idx": 2,
                "user_message": "请进一步搜索“木工”“木模”“工厂”“河岸”“铁路”“工具”和“夹具”等词，分析工业历史与木工传统如何相互连接。引用证据时请标明来源文件，不要编造文件里没有的工厂或地标。",
            },
            {
                "idx": 3,
                "user_message": "请把结果写入“输出/托莱多工业与木工主题分析.md”。报告需要包含主题—证据表、不同产业对木工实践的影响，以及 3 个可以用于后续社区工作坊的课程主题建议。",
            },
        ],
        "expected_artifacts": ["输出/托莱多工业与木工主题分析.md"],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_personal_program_slogans_86784_zh",
        "workspace_files": [
            {
                "path": "青年项目/项目简介.md",
                "content": (
                    "# Rooted Resilience\n\n"
                    "正式名称：Rooted Resilience: Trauma-Informed Youth Empowerment Program\n"
                    "地区：Routt County\n"
                    "受众：青少年、家庭、社区合作伙伴和资助方\n"
                    "使命关键词：结构化支持、情绪成长、复原力、社区连接\n"
                ),
            },
            {
                "path": "青年项目/品牌语气.md",
                "content": (
                    "- 温暖、可信、不过度承诺\n"
                    "- 避免给青少年贴标签\n"
                    "- 社交媒体版本不超过 140 个字符\n"
                    "- 原始候选语：Rooted in Compassion, Branching Toward Hope\n"
                ),
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "请阅读“青年项目/项目简介.md”和“青年项目/品牌语气.md”，先提出 6 条适合资助申请和社区宣传的英文口号，并用一句中文说明每条如何体现项目使命。",
            },
            {
                "idx": 2,
                "user_message": "请从刚才的方向继续提炼 3～5 条更适合社交媒体的短版本。每条都要符合品牌语气文件中的长度和措辞限制，并避免改变项目的创伤知情定位。",
            },
            {
                "idx": 3,
                "user_message": "请依据两个工作区文件选择最符合要求的两条短口号，并与品牌语气文件里的原始候选语一起写入“RootedResilience_Slogans.txt”。文件中还要简短说明三条口号各自适合的使用场景。",
            },
        ],
        "expected_artifacts": ["RootedResilience_Slogans.txt"],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_education_algae_count_report_19846_zh",
        "workspace_files": [
            {
                "path": "研究数据/泻湖藻类计数.csv",
                "content": "sample,timepoint,cells_per_ml\nLagoon-A,before,3420\nLagoon-A,after,2015\n",
            },
            {
                "path": "研究数据/报告要求.md",
                "content": "计算同一样本处理前后的细胞数下降量。原始数值文件使用 cells_per_ml 单位。结果文件只写整数结果并以换行结尾；另附一份 Markdown 计算说明。\n",
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "请读取“研究数据/泻湖藻类计数.csv”和报告要求，计算 Lagoon-A 每毫升藻类细胞数从处理前到处理后下降了多少，并把纯数字结果写入工作区根目录的“lagoons_algae_drop.txt”。不要直接采用我在问题里给出的数字，因为数值应来自 CSV。",
            },
            {
                "idx": 2,
                "user_message": "请重新读取结果文件核验其路径、内容和末尾换行，然后生成“输出/藻类计数计算说明.md”，简要写出数据来源、计算式、单位和最终下降量。",
            },
        ],
        "expected_artifacts": [
            "lagoons_algae_drop.txt",
            "输出/藻类计数计算说明.md",
        ],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_education_sensor_calibration_69499_zh",
        "workspace_files": [
            {
                "path": "传感器/校准要求.md",
                "content": (
                    "# 传感器套件校准字段\n\n"
                    "- 顶层：schema_version、suite_id、generated_at、sensors\n"
                    "- IMU：accelerometer_bias{x,y,z}、gyroscope_bias{x,y,z}、scale_factor、units\n"
                    "- LiDAR：range_offset_mm、angle_offset_deg、min_range_m、max_range_m、units\n"
                    "- 未提供的实测校准值必须使用 null，不得猜测。\n"
                    "- suite_id：field-suite-07；schema_version：1.0\n"
                ),
            },
            {
                "path": "传感器/量程默认值.csv",
                "content": "sensor,min_range_m,max_range_m,units\nLiDAR,0.5,120.0,metric\n",
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "请根据“传感器/校准要求.md”和“传感器/量程默认值.csv”创建工作区根目录的“sensor-calibration.json”。保留所有必需字段，填入已知标识和量程；没有实测值的校准字段请写成 null，不要虚构。",
            },
            {
                "idx": 2,
                "user_message": "请用本地工具验证 sensor-calibration.json 是合法 JSON，再生成“输出/传感器校准填写说明.md”，逐项指出 IMU 和 LiDAR 的实测值应该填到哪些 JSON 路径，并列出当前仍为 null 的字段。",
            },
        ],
        "expected_artifacts": [
            "sensor-calibration.json",
            "输出/传感器校准填写说明.md",
        ],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_education_reproducible_db_config_107853_zh",
        "workspace_files": [
            {
                "path": "分析项目/db_config.template.yaml",
                "content": (
                    "host: localhost\n"
                    "port: 5432\n"
                    "database: flask_api\n"
                    "user: app_user\n"
                    "password: example_password\n"
                ),
            },
            {
                "path": "分析项目/环境说明.md",
                "content": (
                    "# 环境约定\n\n"
                    "- ENV 可取 dev、staging、prod，默认 dev。\n"
                    "- 环境变量：POSTGRES_HOST、POSTGRES_PORT、POSTGRES_DB、POSTGRES_USER、DB_PASSWORD。\n"
                    "- 可选项：sslmode 默认 prefer；connect_timeout 默认 10 秒。\n"
                    "- 环境变量应能覆盖配置文件中的值。\n"
                ),
            },
            {
                "path": "分析项目/requirements.txt",
                "content": "PyYAML\n",
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "我正在准备一个可复现的数据分析项目。请先读取“分析项目/db_config.template.yaml”，在同一目录创建“db_config.yaml”，保持标准 YAML 键值结构，并确认基础 PostgreSQL 参数完整。",
            },
            {
                "idx": 2,
                "user_message": "请在“分析项目”目录创建“load_secure_config_example.py”，用 PyYAML 加载 db_config.yaml，并提供一个可以直接运行的简短示例。",
            },
            {
                "idx": 3,
                "user_message": "现在请消除配置中的明文密码：把 YAML 中的密码改成 ${DB_PASSWORD}，并更新 Python 脚本，使它能在运行时解析环境变量。不要在代码里写入任何真实密码。",
            },
            {
                "idx": 4,
                "user_message": "请根据“环境说明.md”增加 sslmode 和 connect_timeout 两个可选配置，并在加载脚本里加入校验函数：必需字段缺失时给出明确错误，可选字段缺失时使用文档中的默认值。",
            },
            {
                "idx": 5,
                "user_message": "最后请支持 dev、staging、prod 三种环境：通过 ENV 选择环境配置，同时允许 POSTGRES_HOST、POSTGRES_DB、POSTGRES_USER 等单项环境变量继续覆盖。完成后运行一个不含秘密值的本地自检，并保留最终 YAML 和 Python 文件。",
            },
        ],
        "expected_artifacts": [
            "分析项目/db_config.yaml",
            "分析项目/load_secure_config_example.py",
        ],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_education_fibonacci_file_refactor_23489_zh",
        "workspace_files": [
            {
                "path": "练习/fibonacci_starter.py",
                "content": (
                    "def fibonacci(n):\n"
                    "    a, b = 0, 1\n"
                    "    for _ in range(n):\n"
                    "        print(a, end=' ')\n"
                    "        a, b = b, a + b\n\n"
                    "fibonacci(20)\n"
                ),
            },
            {
                "path": "练习/README.md",
                "content": (
                    "目标：逐步把打印型斐波那契函数改造成可复用生成器。\n"
                    "最终版本应能无限生成 (index, value)，测试时必须使用 itertools.islice 限制项数，避免无限循环。\n"
                ),
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "请读取并运行“练习/fibonacci_starter.py”，确认它当前会输出什么。然后复制为“练习/fibonacci.py”，后续修改都只在新文件中进行，不要改动 starter 文件。",
            },
            {
                "idx": 2,
                "user_message": "请编辑 fibonacci.py，让函数返回一个列表而不是直接打印，并增加一个明确参数，用于选择序列从 0 开始还是从 1 开始。运行几个小输入验证行为。",
            },
            {
                "idx": 3,
                "user_message": "在保留可读性的前提下，把列表版本进一步改成使用 yield 的生成器，让调用方可以惰性获取数值。请运行一个只取前 10 项的示例。",
            },
            {
                "idx": 4,
                "user_message": "请把生成器改成无限版本，不再要求传入固定 n。演示时必须限制读取项数，不能让命令无限运行。",
            },
            {
                "idx": 5,
                "user_message": "最终请让无限生成器返回 (索引, 数值) 二元组，并创建“练习/test_fibonacci.py”，使用 itertools.islice 验证前 10 个二元组。运行测试并保留最终代码。",
            },
        ],
        "expected_artifacts": [
            "练习/fibonacci.py",
            "练习/test_fibonacci.py",
        ],
    },
    {
        "schema_version": "sandbox_task.v1",
        "task_id": "tooluse_education_exam_study_plan_file_2604_zh",
        "workspace_files": [
            {
                "path": "学习资料/考试安排.csv",
                "content": (
                    "subject,exam_date,priority_topics\n"
                    "数学,2027-05-15,函数与微积分基础\n"
                    "物理,2027-05-20,力学与公式推导\n"
                    "历史,2027-05-25,论述题与时间线\n"
                ),
            },
            {
                "path": "学习资料/学习偏好.md",
                "content": "- 每周学习 6 天，周日休息。\n- 每天最多学习 3 小时。\n- 希望不同科目交替安排，避免连续三小时只学一科。\n",
            },
        ],
        "turns": [
            {
                "idx": 1,
                "user_message": "请先读取“学习资料/考试安排.csv”和“学习资料/学习偏好.md”，核对考试顺序、可用学习时间和优先主题，并说明制订计划时还需要做哪些合理假设。先不要创建最终计划文件。",
            },
            {
                "idx": 2,
                "user_message": "请按工作区里的日期和每天最多 3 小时的限制，创建“学习资料/学习计划.md”。计划要让临近考试的科目获得更高权重，同时保留另外两科的复习。",
            },
            {
                "idx": 3,
                "user_message": "请编辑学习计划，为物理公式推导和历史论述题分别加入具体练习方法，并在每周安排一次数学错题回顾。不要改变 CSV 中的考试日期。",
            },
            {
                "idx": 4,
                "user_message": "最后请把每天 3 小时中的最后 30 分钟明确标为复盘时间，并检查每天总时长没有超过限制。请在文件末尾添加一份按科目划分的复盘检查清单。",
            },
        ],
        "expected_artifacts": ["学习资料/学习计划.md"],
    },
]


def main() -> None:
    task_ids = [task["task_id"] for task in TASKS]
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("duplicate task_id")

    for task in TASKS:
        if task["schema_version"] != "sandbox_task.v1":
            raise ValueError(f"bad schema for {task['task_id']}")
        if len(task["turns"]) < 2:
            raise ValueError(f"task is not multi-turn: {task['task_id']}")
        if not task["workspace_files"]:
            raise ValueError(f"task has no workspace files: {task['task_id']}")
        if not task["expected_artifacts"]:
            raise ValueError(f"task has no expected artifacts: {task['task_id']}")
        input_paths = {item["path"] for item in task["workspace_files"]}
        overlap = input_paths.intersection(task["expected_artifacts"])
        if overlap:
            raise ValueError(
                f"expected artifacts already exist for {task['task_id']}: {overlap}"
            )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8") as output_file:
        for task in TASKS:
            output_file.write(
                json.dumps(task, ensure_ascii=False, separators=(",", ":")) + "\n"
            )


if __name__ == "__main__":
    main()
