#!/usr/bin/env python3
"""Build simple personal-life and education tasks for the fixed OpenCode harness."""

from __future__ import annotations

import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT_ROOT / "tool_use_data.jsonl"
OUTPUT_DIR = PROJECT_ROOT / "data" / "02_simple_harness"
OUTPUT = OUTPUT_DIR / "tool_use_data_personal_education_simple_harness_tasks.jsonl"
OUTPUT_ZH = OUTPUT_DIR / "tool_use_data_personal_education_simple_harness_tasks_zh.jsonl"
OUTPUT_ZH_FUNCDEX = (
    OUTPUT_DIR / "tool_use_data_personal_education_simple_harness_tasks_zh_funcdex.jsonl"
)


# Source line numbers are 1-based. The original user messages are copied verbatim.
SELECTIONS = [
    {
        "source_line": 1557,
        "task_id": "tooluse_personal_split_rent_multiturn_001",
        "scene_domain": "通用个人生活",
        "scene_category": "多人协调与共同事务",
        "recommended_harness_tools": ["bash"],
        "expected_artifacts": [],
        "selection_reason": "五轮都围绕合租费用按面积分摊，只是逐步增加水电、室友、涨租和家政费。",
    },
    {
        "source_line": 56654,
        "task_id": "tooluse_personal_purchase_tax_multiturn_002",
        "scene_domain": "通用个人生活",
        "scene_category": "日常信息查找与消费比较",
        "recommended_harness_tools": ["bash"],
        "expected_artifacts": [],
        "selection_reason": "两轮分别计算税前总价和含税总价，输入完整且只涉及基础算术。",
    },
    {
        "source_line": 32380,
        "task_id": "tooluse_personal_granddaughter_fibonacci_multiturn_003",
        "scene_domain": "通用个人生活",
        "scene_category": "兴趣与技能学习",
        "recommended_harness_tools": ["bash"],
        "expected_artifacts": [],
        "selection_reason": "三轮围绕给孙女讲解斐波那契数列，只是把输出范围从 10 项扩展到 20 项。",
    },
    {
        "source_line": 2425,
        "task_id": "tooluse_personal_esoteric_explanation_multiturn_004",
        "scene_domain": "通用个人生活",
        "scene_category": "知识理解与生活说明",
        "recommended_harness_tools": [],
        "expected_artifacts": [],
        "selection_reason": "五轮从词义、例句逐步过渡到入门资源推荐，均为低难度解释与选择。",
    },
    {
        "source_line": 1724,
        "task_id": "tooluse_personal_family_business_names_multiturn_005",
        "scene_domain": "通用个人生活",
        "scene_category": "个人写作、沟通与表达",
        "recommended_harness_tools": [],
        "expected_artifacts": [],
        "selection_reason": "三轮都是根据逐步补充的家庭传统生成名称，不需要查询、预订或外部账号。",
    },
    {
        "source_line": 2604,
        "task_id": "tooluse_education_study_schedule_multiturn_001",
        "scene_domain": "教育与科研",
        "scene_category": "学习材料理解与学习支持",
        "recommended_harness_tools": [],
        "expected_artifacts": [],
        "selection_reason": "四轮通过补充考试日期和可用时间完善学习计划，信息都由用户逐轮提供。",
    },
    {
        "source_line": 29900,
        "task_id": "tooluse_education_recursion_basics_multiturn_002",
        "scene_domain": "教育与科研",
        "scene_category": "学习材料理解与学习支持",
        "recommended_harness_tools": ["bash"],
        "expected_artifacts": [],
        "selection_reason": "两轮只要求解释递归、运行基础示例并补充基线条件示例。",
    },
    {
        "source_line": 23489,
        "task_id": "tooluse_education_fibonacci_python_multiturn_003",
        "scene_domain": "教育与科研",
        "scene_category": "学习材料理解与学习支持",
        "recommended_harness_tools": ["bash"],
        "expected_artifacts": [],
        "selection_reason": "五轮都在同一个简单斐波那契函数上做小幅修改，可用本地 Python 逐步验证。",
    },
    {
        "source_line": 2610,
        "task_id": "tooluse_education_mental_math_multiturn_004",
        "scene_domain": "教育与科研",
        "scene_category": "学习材料理解与学习支持",
        "recommended_harness_tools": ["bash"],
        "expected_artifacts": [],
        "selection_reason": "四轮围绕一次乘法及 125、25、75 的心算技巧展开，计算负担很低。",
    },
    {
        "source_line": 8154,
        "task_id": "tooluse_education_candy_fractions_multiturn_005",
        "scene_domain": "教育与科研",
        "scene_category": "教学、课程与评价材料设计",
        "recommended_harness_tools": ["bash"],
        "expected_artifacts": [],
        "selection_reason": "五轮用分糖情境解释除法和分数，并比较简单的实际切分方法。",
    },
]


ZH_TURNS = {
    1557: [
        "我正在和室友分摊新公寓的房租。每月总房租是 2,845 美元，我的卧室面积是 180 平方英尺，另一位室友的卧室面积是 150 平方英尺。我们商量好按卧室面积的比例分摊房租。你能准确计算出我们各自需要支付多少吗？",
        "如果再加上每月 250 美元的水电费，并且仍然按照相同的卧室面积比例分摊，你能计算出我们各自需要支付多少吗？",
        "如果第三位室友下个月搬进来，他的卧室面积是 120 平方英尺，那么房租（2,845 美元）和水电费（250 美元）按照三个人的卧室面积比例分摊后，每个人每月总共需要支付多少？",
        "明白了，谢谢！还有最后一个问题：如果明年房租上涨到 3,000 美元，而水电费仍为 250 美元，并且继续按照相同方式分摊，那么我们每个人新的月付款分别是多少？",
        "如果我们还决定每月共同支付 150 美元的家政服务费，并且也按照卧室面积比例分摊，那么每个人最终总共需要支付多少？",
    ],
    56654: [
        "我需要计算购买 7 件相同商品的总费用，每件价格为 8.25 美元。请问税前总共需要支付多少？",
        "谢谢你的计算。如果还需要在刚才算出的税前总价基础上加收 7.5% 的销售税，最终需要支付多少？",
    ],
    32380: [
        "我正在帮助孙女完成一个关于斐波那契数列的数学项目。你能先为我计算这个数列的前 10 项吗？",
        "你能继续计算第 10 项之后的 5 项吗？我孙女想看看这个数列如何继续增长。她对这些数字在自然界中的出现方式很感兴趣，我也想让她看到这个规律会不断延续。",
        "你能计算斐波那契数列的前 20 项吗？我孙女很好奇这些数字如何增长，以及相邻项的比值如何逐渐接近我们之前谈到的那个特殊数值。她一直在数花瓣，并注意到紫菀常有 21 片花瓣、雏菊常有 34 片花瓣，所以想看看这个规律在更大的数字中是否仍然成立。",
    ],
    2425: [
        "我正在读一篇文章，其中在不同语境下多次使用了单词“esoteric”，但我不太确定它的各种含义。你能给我完整解释一下这个词，让我理解文章中是怎么使用它的吗？",
        "谢谢你的解释！你能针对刚才提到的每一种含义分别提供几个例句吗？这样我可以更直观地理解它们在语境中的用法。",
        "这些例句非常有帮助！我注意到“esoteric”通常给人一种令人畏惧或具有排他性的感觉，好像只有“圈内人”才能理解。你能举一些更积极、更容易接近的用法吗？例如，教师或作者把深奥知识分享出来，让它不再晦涩难懂。",
        "这个例子很好！你知道哪些书籍、课程或教师以成功“揭秘”深奥主题而闻名吗？也就是说，他们能把令人畏惧的主题讲得让普通人也愿意学习和享受。",
        "你整理的入门清单很棒！对于一个很容易被吓退、几乎没有任何基础的人，你个人最推荐哪一个作为最温和的入门选择？最好像轻松聊天而不是正式讲课，而且只投入 15～20 分钟也能学到一个有趣的小知识。有没有一个特别符合这种感觉的选择？",
    ],
    1724: [
        "我想创办一家结合墨西哥美食和社区聚会的企业，希望名称既能体现我的文化传统，也能传达热情好客的氛围。你能给我一些融合“墨西哥美食”和“社区中心”主题的名称吗？我希望这些名称温暖、亲切，并且扎根于文化自豪感。",
        "这些名称里，能够体现团聚精神和文化认同的方向最打动我。我们能不能再想一些更侧重家庭传统和代际联系的名称？可以使用“abuelo's table”或“familia”这样的关键词，营造温暖的多代同堂感觉。我还希望名称能含蓄地体现代代相传的故事和食谱。",
        "我还想听听融入具体家庭传统的名称！例如，我最喜欢的回忆之一是圣诞节和祖母一起做玉米粽，或者在家庭聚会中教孙子跳 folklórico。你能生成一些名称，含蓄地体现以下传统吗：制作玉米粽的聚会（“tamaladas”）、代际共同舞蹈（“bailar en familia”），以及围炉讲故事（“cuentos junto al fogón”）。也可以把这些概念与“传承”“圆环”或“桥梁”等词结合，强调代际连接。请继续保持温暖感，同时加入更鲜明的文化元素。",
    ],
    2604: [
        "我需要帮助规划即将到来的考试复习时间。你能先询问我有哪些科目，以及每门考试安排在什么时候吗？",
        "我要考数学、物理和历史。数学考试是 5 月 15 日，物理考试是 5 月 20 日，历史考试是 5 月 25 日。",
        "我每天大约可以学习 3 个小时。",
        "我觉得这个计划可行，不过你能针对物理公式推导和历史论文练习推荐一些具体的学习方法吗？另外，我可以每天增加 30 分钟复习，而不是占用每次学习时段最后的 30 分钟吗？",
    ],
    29900: [
        "我正在学习编程中的递归。你能先解释递归是什么，然后帮我运行一个简单的 Python 示例吗？",
        "你能解释一下递归中的基线条件是如何工作的吗？还可以再给一个例子，比如用递归计算斐波那契数列。",
    ],
    23489: [
        "我正在编写一个计算斐波那契数列前 20 项的 Python 脚本，但不确定实现是否正确。你能帮我验证输出吗？下面是我使用的代码：\n\n```python\ndef fibonacci(n):\n    a, b = 0, 1\n    for _ in range(n):\n        print(a, end=' ')\n        a, b = b, a + b\n\nfibonacci(20)\n```\n\n我想看看这段代码实际会打印哪些数字。",
        "谢谢你确认输出！你能告诉我如何修改这个函数，让它返回斐波那契数列的列表，而不是直接打印吗？最好还能提供一个选项，让数列可以从 1 而不是 0 开始。",
        "这非常有帮助，谢谢！还有一个问题：你能把这个函数改成真正的生成器吗，也就是使用 yield，而不是一次返回完整列表？这样我就可以惰性迭代这些数字，不必把它们全部保存在内存中。",
        "太好了，生成器方法正是我需要的！如果我想把刚才的生成器版本改成真正的无限生成器，应该怎么做？也就是说，我不想再指定固定的 n，而是让它不断生成斐波那契数，直到我主动中断循环。",
        "谢谢！如果我还想让无限生成器同时返回索引和斐波那契数，例如 (0, 0)、(1, 1)、(2, 1)、(3, 2)……，应该怎样修改最后这个版本？请给我看看修改后的代码。",
    ],
    2610: [
        "我正在处理一个重要项目，需要知道 4789 乘以 125 的结果，但手边没有计算器。你能告诉我答案吗？",
        "谢谢你的答案！你能逐步展示刚才这个乘法是如何计算的吗？",
        "这很有帮助，谢谢！如果没有纸和计算器，需要快速估算刚才的乘积，最快的心算技巧是什么？比如先把 125 看成 1000÷8，这样做可以吗？",
        "把 125 看成 1000÷8 的方法很巧妙！对于 25 或 75 这类常见乘数，有没有类似的“先除以一个较小数字”的心算技巧？",
    ],
    8154: [
        "我想在课堂活动中把 150 块糖平均分给 8 名学生。每名学生可以先分到多少整块糖？这些糖能不能让每个人得到完全相同的数量？",
        "谢谢你的计算！如果有糖剩下来，而我又想确保每名学生最终得到的数量完全相同，可以把余下的糖切成小份再平均分吗？还是应该把额外的糖只分给部分学生？具体应该怎么分？",
        "如果我选择把余下的糖切开后平均分给所有人，实际操作中最简单的方法是什么？是先给每名学生分整块糖，再把余下部分切成相同的小份，还是有更容易操作的分法？",
        "明白了。实际切糖时，把余下的整块糖统一切成四等份，再按需要分给每名学生，会不会比直接切出每个人需要的长条形份量更容易？哪种方法更容易保证大小均匀，也不会产生太多细碎的小块？",
        "如果最终采用四等分的切法，把两块糖叠在一起再切，能否减少切割次数？还是说这样反而更难保证每一小块大小和厚度一致？",
    ],
}


def main() -> None:
    requested = {item["source_line"]: item for item in SELECTIONS}
    if len(requested) != len(SELECTIONS):
        raise ValueError("duplicate source line in selections")

    source_records: dict[int, dict] = {}
    with SOURCE.open("r", encoding="utf-8") as source_file:
        for line_number, line in enumerate(source_file, start=1):
            if line_number in requested:
                source_records[line_number] = json.loads(line)

    missing = sorted(set(requested) - set(source_records))
    if missing:
        raise ValueError(f"source lines not found: {missing}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with (
        OUTPUT.open("w", encoding="utf-8") as output_file,
        OUTPUT_ZH.open("w", encoding="utf-8") as zh_output_file,
        OUTPUT_ZH_FUNCDEX.open("w", encoding="utf-8") as zh_funcdex_output_file,
    ):
        for selection in SELECTIONS:
            source_line = selection["source_line"]
            source_record = source_records[source_line]
            user_messages = [
                message["content"]
                for message in source_record["messages"]
                if message.get("role") == "user"
            ]
            if len(user_messages) < 2:
                raise ValueError(
                    f"expected a multi-turn task at source line {source_line}, "
                    f"got {len(user_messages)} user message(s)"
                )

            source_tool_calls = sorted(
                {
                    tool_call.get("name")
                    for message in source_record["messages"]
                    for tool_call in message.get("tool_calls") or []
                    if tool_call.get("name")
                }
            )
            task = {
                "schema_version": "sandbox_task.v1",
                "task_id": selection["task_id"],
                "workspace_files": [],
                "turns": [
                    {"idx": index, "user_message": content}
                    for index, content in enumerate(user_messages, start=1)
                ],
                "expected_artifacts": selection["expected_artifacts"],
                "scene_domain": selection["scene_domain"],
                "scene_category": selection["scene_category"],
                "complexity": "simple_multiturn",
                "recommended_harness_tools": selection[
                    "recommended_harness_tools"
                ],
                "selection_reason": selection["selection_reason"],
                "source": {
                    "file": SOURCE.name,
                    "line": source_line,
                    "id": source_record["id"],
                    "original_tool_calls": source_tool_calls,
                },
            }
            output_file.write(
                json.dumps(task, ensure_ascii=False, separators=(",", ":")) + "\n"
            )

            zh_messages = ZH_TURNS.get(source_line)
            if zh_messages is None:
                raise ValueError(f"missing Chinese translation for line {source_line}")
            if len(zh_messages) != len(user_messages):
                raise ValueError(
                    f"translation turn mismatch at source line {source_line}: "
                    f"source={len(user_messages)}, zh={len(zh_messages)}"
                )
            zh_task = {
                **task,
                "task_id": f'{task["task_id"]}_zh',
                "turns": [
                    {"idx": index, "user_message": content}
                    for index, content in enumerate(zh_messages, start=1)
                ],
                "language": "zh-CN",
                "translated_from_task_id": task["task_id"],
            }
            zh_output_file.write(
                json.dumps(zh_task, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            )

            zh_funcdex_task = {
                "schema_version": zh_task["schema_version"],
                "task_id": zh_task["task_id"],
                "workspace_files": zh_task["workspace_files"],
                "turns": zh_task["turns"],
                "expected_artifacts": zh_task["expected_artifacts"],
            }
            zh_funcdex_output_file.write(
                json.dumps(
                    zh_funcdex_task,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                + "\n"
            )


if __name__ == "__main__":
    main()
