"""jev (TypeSafe System One) as a fast layout judge for v4 page tuning.

Feeds STRUCTURAL geometry (regions, element boxes, font sizes, text samples)
—not pixels— and asks typed acceptability/design questions. Used during the
2026-09-22 page-tuning session to pick between deterministic fix options.

Usage:
    python experiments/typesafe/layout_judge.py          # page_5 table options
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

API_URL = "https://api.typesafe.ai/v1/systemone"


def load_key() -> str:
    key = os.environ.get("TYPE_SAFE_API_KEY") or os.environ.get("TYPESAFE_API_KEY", "")
    if key:
        return key
    for line in (REPO_ROOT / ".env").read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s*(TYPESAFE_API_KEY|TYPE_SAFE_API_KEY)\s*=\s*(\S+)\s*$", line)
        if match:
            return match.group(2)
    return ""


def evaluate(session, state, questions):
    resp = session.post(
        API_URL,
        json={"state": state, "model": "jev-latest", "questions": questions},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["answers"]


# --- page_5: the 12-fragment comparison table (3 headers + 3x3 cells) -------

PAGE5_STATE = {
    "page": {
        "canvas": [1080, 1440],
        "safe_margin": 80,
        "task_kind": "comparison",
        "content": "一张三列对比表：表头3格（产品类型/适用场景/注意事项），数据3行x3格，每格约8-16个中文字",
        "family": "pink_red (美容类，粉红编辑风)",
    },
    "options": {
        "A_heading_as_header": {
            "description": "3个表头放入页面顶部 heading 展示区（大字号，类似页标题），9个数据格进入 comparison_grid 左右对称栏",
            "risk": "表头当页标题用，视觉上表头与数据分离",
        },
        "B_whole_table_body": {
            "description": "整张表（表头+数据）作为一个网格单元放入 body/网格区，表头用 body 字号加粗，不占用 heading 展示区",
            "risk": "页面没有大标题，顶部略空",
        },
        "C_split_rows": {
            "description": "表格拆成两页：第一页表头+前2行，第二页后1行+总结，每行获得更大展示面积",
            "risk": "读者需要翻页才能看完整表",
        },
        "D_heading_summary": {
            "description": "heading 展示区放一句概括对比要点的大标题（新增摘要文案不可行时放弃），表格整体进 body 网格",
            "risk": "现有12个碎片里没有概括句，需要改动内容",
        },
    },
}

PAGE5_QUESTIONS = {
    "best_option": {
        "type": "choice",
        "instructions": (
            "一个 1080x1440 的小红书对比页，内容是一张 3列x4行（含表头）的中型对比表。"
            "在四个排版方案中选出对读者最易读、最符合小红书图文习惯的一个。"
            "不允许改动内容文字本身。"
        ),
        "criteria": {
            "A_heading_as_header": "表头做大放展示区，数据进对称栏",
            "B_whole_table_body": "整表进正文网格，表头加粗正文字号",
            "C_split_rows": "拆两页，每行更大",
            "D_heading_summary": "展示区放概括句（需新文案，不可行则不选）",
        },
    },
    "table_needs_heading": {
        "type": "noul",
        "instructions": (
            "一个以对比表为绝对主体的内容页（无其他段落），不设置大号页标题、"
            "直接以加粗表头开场，是否仍算合格的卡片排版？"
        ),
        "criteria": {
            "true": "表格页可以没有大标题，加粗表头即可开场",
            "false": "没有大标题的表格页不合格",
        },
    },
    "split_acceptable": {
        "type": "noul",
        "instructions": (
            "3x4 的中型对比表拆成两页展示（第二页只剩一行+总结），"
            "对读者的信息获取是否可接受？"
        ),
        "criteria": {
            "true": "可接受，翻页看完整表没问题",
            "false": "不可接受，一张表必须在一页内",
        },
    },
}


def main() -> None:
    session = requests.Session()
    session.headers.update(
        {"Authorization": f"Bearer {load_key()}", "Content-Type": "application/json"}
    )
    answers = evaluate(session, PAGE5_STATE, PAGE5_QUESTIONS)
    print(json.dumps(answers, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
