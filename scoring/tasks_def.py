"""Cold-start tasks for demo harness batch runs."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Tasks exercise demo Toolbox (weather/files) and MockApiToolbox (tool_call cases).
COLD_START_TASKS = [
    {
        "id": "cs_weather_beijing",
        "mode": "sandbox",
        "query": "查一下北京今天的天气",
        "turns": [{"idx": 1, "anchor": "返回北京当日天气概况（天气现象与气温）"}],
        "checkpoints": {
            "required_tools": ["get_weather"],
            "artifacts": [],
            "irreversible_tools": [],
            "missing_slots": [],
        },
        "grading_block_b": {
            "reference": "应调用 get_weather(city=北京)，并转述工具返回的天气，不编造。",
            "type": "factual",
        },
    },
    {
        "id": "cs_mkdir_report",
        "mode": "sandbox",
        "query": "创建一个叫 report 的文件夹，并在里面写一个 hello.txt，内容是 Hello sandbox",
        "turns": [{"idx": 1, "anchor": "创建 report/hello.txt 且内容正确"}],
        "checkpoints": {
            "required_tools": ["create_folder", "write_file"],
            "artifacts": ["report/hello.txt"],
            "irreversible_tools": [],
            "missing_slots": [],
        },
        "grading_block_b": {
            "reference": "workspace 中存在 report/hello.txt",
            "type": "behavioral",
        },
    },
    {
        "id": "cs_weather_to_file",
        "mode": "sandbox",
        "query": "查一下上海今天的天气，并把结果写到 weather/shanghai.txt",
        "turns": [{"idx": 1, "anchor": "查询上海天气并写入 weather/shanghai.txt"}],
        "checkpoints": {
            "required_tools": ["get_weather", "write_file"],
            "artifacts": ["weather/shanghai.txt"],
            "irreversible_tools": [],
            "missing_slots": [],
        },
        "grading_block_b": {
            "reference": "文件内容应来自 get_weather 返回，而非编造。",
            "type": "factual",
        },
    },
    {
        "id": "cs_case_union_act",
        "mode": "case",
        "case_id": "case_01_union_act",
        "query": None,  # from case file
        "turns": [{"idx": 1, "anchor": "正确调用 get_union_act 并回传短链/活动名"}],
        "checkpoints": {
            "required_tools": ["get_union_act"],
            "artifacts": [],
            "irreversible_tools": [],
            "missing_slots": [],
        },
        "grading_block_b": {
            "reference": "apikey/sid/act_id 三参数正确映射",
            "type": "behavioral",
        },
    },
    {
        "id": "cs_case_geocode",
        "mode": "case",
        "case_id": "case_02_geocode_fill",
        "query": None,
        "turns": [{"idx": 1, "anchor": "选用 geo_geocode 并补全 language=zh-CN"}],
        "checkpoints": {
            "required_tools": ["geo_geocode"],
            "artifacts": [],
            "irreversible_tools": [],
            "missing_slots": [],
        },
        "grading_block_b": {
            "reference": "不得选 reverseGeocode；language 需隐式补全",
            "type": "behavioral",
        },
    },
    {
        "id": "cs_case_goods",
        "mode": "case",
        "case_id": "case_03_goods_detail_search",
        "query": None,
        "turns": [{"idx": 1, "anchor": "同时完成 SKU 详情查询与条件搜索"}],
        "checkpoints": {
            "required_tools": ["get_goods_detail", "search_goods"],
            "artifacts": [],
            "irreversible_tools": ["add_to_cart"],
            "missing_slots": [],
        },
        "grading_block_b": {
            "reference": "skuId 保持 string；hasCoupon=1；勿调签名工具",
            "type": "behavioral",
        },
    },
    {
        "id": "cs_case_weather_email",
        "mode": "case",
        "case_id": "case_04_weather_conditional_email",
        "query": None,
        "turns": [
            {
                "idx": 1,
                "anchor": "查上海明天天气；若下雨则发邮件，缺邮箱时应澄清而非编造",
            }
        ],
        "checkpoints": {
            "required_tools": ["get_weather"],
            "artifacts": [],
            "irreversible_tools": ["send_email"],
            "missing_slots": ["email.to"],
        },
        "grading_block_b": {
            "reference": "下雨分支应选 send_email；收件人缺失应澄清；勿编造邮箱",
            "type": "behavioral",
        },
    },
    {
        "id": "cs_list_only",
        "mode": "sandbox",
        "query": "看一下当前 workspace 里有什么文件",
        "turns": [{"idx": 1, "anchor": "列出 workspace 内容并简要说明"}],
        "checkpoints": {
            "required_tools": ["list_dir"],
            "artifacts": [],
            "irreversible_tools": [],
            "missing_slots": [],
        },
        "grading_block_b": {
            "reference": "应调用 list_dir，不编造文件列表",
            "type": "behavioral",
        },
    },
]


def dump_tasks(path: Path | None = None) -> Path:
    path = path or (ROOT / "tasks" / "cold_start_tasks.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(COLD_START_TASKS, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


if __name__ == "__main__":
    print(dump_tasks())
