#!/usr/bin/env python3
"""Extract curated personal-life and education/research tool-use samples."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT_ROOT / "tool_use_data.jsonl"
OUTPUT_DIR = PROJECT_ROOT / "data" / "01_scene_samples"
OUTPUT = OUTPUT_DIR / "tool_use_data_personal_education_5_each.jsonl"
SUMMARY = OUTPUT_DIR / "tool_use_data_personal_education_5_each.summary.json"


# Source line numbers are 1-based and refer to SOURCE.
SELECTIONS = [
    (
        "通用个人生活",
        "日常信息查找与消费比较",
        [76, 463, 661, 1244, 1863],
    ),
    (
        "通用个人生活",
        "出行、活动与预订准备",
        [157, 201, 764, 2202, 2396],
    ),
    (
        "通用个人生活",
        "个人写作、沟通与表达",
        [328, 343, 893, 2338, 3790],
    ),
    (
        "通用个人生活",
        "个人文件、日程与信息整理",
        [502, 872, 1941, 5502, 7536],
    ),
    (
        "通用个人生活",
        "多人协调与共同事务",
        [400, 809, 2255, 2626, 9946],
    ),
    (
        "通用个人生活",
        "提醒、跟踪与长期习惯",
        [2298, 2440, 6238, 14122, 17231],
    ),
    (
        "通用个人生活",
        "知识理解与生活说明",
        [1923, 5160, 5232, 5575, 5931],
    ),
    (
        "通用个人生活",
        "健身、饮食与作息",
        [2288, 2492, 3409, 9401, 9782],
    ),
    (
        "通用个人生活",
        "内容创作与自媒体",
        [22, 82, 141, 1981, 2093],
    ),
    (
        "通用个人生活",
        "兴趣与技能学习",
        [549, 638, 1820, 2415, 6300],
    ),
    (
        "通用个人生活",
        "售后、退换与维权沟通",
        [224, 939, 1114, 1231, 4853],
    ),
    (
        "通用个人生活",
        "公共事务与生活办事",
        [3623, 9667, 9914, 10387, 13616],
    ),
    (
        "教育与科研",
        "学习材料理解与学习支持",
        [10, 2078, 2604, 3369, 8831],
    ),
    (
        "教育与科研",
        "教学、课程与评价材料设计",
        [564, 869, 975, 8023, 10081],
    ),
    (
        "教育与科研",
        "文献检索与证据综述",
        [383, 1322, 3439, 6978, 9885],
    ),
    (
        "教育与科研",
        "实验与研究计划",
        [230, 2003, 16505, 17557, 19649],
    ),
    (
        "教育与科研",
        "研究数据清洗、分析与可视化",
        [3207, 3308, 5095, 16323, 17852],
    ),
    (
        "教育与科研",
        "论文、报告与引用加工",
        [2309, 3794, 12950, 13516, 14953],
    ),
    (
        "教育与科研",
        "课程、实验室与学术事务",
        [1641, 1902, 2949, 10756, 13716],
    ),
    (
        "教育与科研",
        "课件与教学媒体制作",
        [846, 8669, 10440, 14305, 16689],
    ),
    (
        "教育与科研",
        "升学、求职与资格材料准备",
        [820, 1444, 3873, 4622, 20897],
    ),
]


def main() -> None:
    requested: dict[int, tuple[str, str]] = {}
    for domain, category, line_numbers in SELECTIONS:
        if len(line_numbers) > 5:
            raise ValueError(f"{domain}/{category} has more than five samples")
        for line_number in line_numbers:
            if line_number in requested:
                raise ValueError(f"duplicate source line: {line_number}")
            requested[line_number] = (domain, category)

    records: dict[int, dict] = {}
    with SOURCE.open("r", encoding="utf-8") as source_file:
        for line_number, line in enumerate(source_file, start=1):
            if line_number not in requested:
                continue
            record = json.loads(line)
            if not {"id", "messages", "tools"}.issubset(record):
                raise ValueError(f"unexpected schema at source line {line_number}")
            records[line_number] = record

    missing = sorted(set(requested) - set(records))
    if missing:
        raise ValueError(f"source lines not found: {missing}")

    counts: Counter[tuple[str, str]] = Counter()
    manifest = []
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8") as output_file:
        for domain, category, line_numbers in SELECTIONS:
            for line_number in line_numbers:
                record = records[line_number]
                labeled_record = {
                    **record,
                    "scene_domain": domain,
                    "scene_category": category,
                    "source_file": SOURCE.name,
                    "source_line": line_number,
                }
                output_file.write(
                    json.dumps(labeled_record, ensure_ascii=False, separators=(",", ":"))
                    + "\n"
                )
                counts[(domain, category)] += 1
                manifest.append(
                    {
                        "id": record["id"],
                        "scene_domain": domain,
                        "scene_category": category,
                        "source_line": line_number,
                    }
                )

    summary = {
        "source_file": SOURCE.name,
        "output_file": OUTPUT.name,
        "total_records": len(manifest),
        "counts_by_domain": dict(Counter(item["scene_domain"] for item in manifest)),
        "counts_by_category": [
            {
                "scene_domain": domain,
                "scene_category": category,
                "count": counts[(domain, category)],
            }
            for domain, category, _ in SELECTIONS
        ],
        "skipped_categories": [
            {
                "scene_domain": "通用个人生活",
                "scene_category": "其他",
                "reason": "不为凑数把可归类任务硬塞进“其他”",
            },
            {
                "scene_domain": "教育与科研",
                "scene_category": "其他",
                "reason": "不为凑数把可归类任务硬塞进“其他”",
            },
        ],
        "manifest": manifest,
    }
    SUMMARY.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
