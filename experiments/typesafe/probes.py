"""One-off probes against the live TypeSafe API before freezing production
prompt shapes. Not part of the test suite; run manually:

    python experiments/typesafe/probes.py

Covers edge cases the experiment fixtures did not:
  p1  router: out-of-scope keyword (laptop shopping)
  p2  router: medical/seek-care keyword (should be flagged, not routed)
  p3  router: today's tie case (熬夜+护肤 both hit at 1) with full option set
  p4  claim : boilerplate-only snippet -> expect `none`
  p5  diversity: candidate vs 4 already-selected topics in ONE batched request
              (production shape: backticked `selected_topics[i]` paths)
  p6  diversity: same pair as p5 but swapped direction (symmetry check)
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from src.domain.profiles import PROFILES  # noqa: E402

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


def ev(session, state, questions):
    resp = session.post(API_URL, json={"state": state, "model": "jev-latest", "questions": questions}, timeout=60)
    resp.raise_for_status()
    return resp.json()["answers"]


DOMAIN_OPTIONS: dict[str, str] = {}
for _domain, _profile in PROFILES.items():
    for _sub in _profile.allowed_subdomains:
        DOMAIN_OPTIONS[f"{_domain}/{_sub}"] = (
            f"账号内容领域 {_domain} 下的 {_sub} 方向，"
            f"典型关键词：{'、'.join(_profile.keyword_map[_sub])}"
        )
DOMAIN_OPTIONS["out_of_scope"] = "不属于美容护肤、养生或健康生活方式内容账号的范畴（如疾病求医、财经、数码等）"

ROUTER_QUESTIONS = {
    "route": {
        "type": "choice",
        "instructions": (
            "一个小红书内容账号收到用户输入的选题方向关键词，判断它属于哪个内容领域与子方向。"
            "选择最贴合的一个选项；如果都不贴合则选 out_of_scope。"
        ),
        "criteria": DOMAIN_OPTIONS,
    },
    "in_scope": {
        "type": "noul",
        "instructions": (
            "该关键词是否适合一个面向大众的美容护肤与生活方式内容账号制作图文？"
            "适合=是；涉及疾病求医、处方、诊疗等=否。"
        ),
    },
}

SENT_SPLIT = r"(?<=[。！？.!?])\s*"


def sentences(text: str) -> list[str]:
    return [p.strip() for p in re.split(SENT_SPLIT, text.strip()) if p.strip()]


def diversity_questions(count: int) -> dict:
    return {
        f"dup_{i}": {
            "type": "noul",
            "instructions": (
                f"判断新选题 `candidate_topic` 与已选选题 `selected_topics[{i}]` 是否实质上是"
                "同一个主题与切入角度（只是措辞不同），会被读者视为重复内容。"
                "聚焦点或目标人群不同则不算重复。"
            ),
            "criteria": {
                "true": "同一主题同一角度，仅换说法，读者会跳过第二篇",
                "false": "主题或切入角度有实质差异，值得分别成篇",
            },
        }
        for i in range(count)
    }


def main() -> None:
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {load_key()}", "Content-Type": "application/json"})

    print("== p1 router: out-of-scope (笔记本电脑选购指南)")
    a = ev(session, {"focus_keyword": "笔记本电脑选购指南"}, ROUTER_QUESTIONS)
    print("  route:", a["route"]["choice"], "p:", a["route"]["probabilities"].get(a["route"]["choice"]),
          "conf:", a["route"]["confidence"], "in_scope:", a["in_scope"]["noul"])

    print("== p2 router: medical (胃疼吃什么药缓解最快)")
    a = ev(session, {"focus_keyword": "胃疼吃什么药缓解最快"}, ROUTER_QUESTIONS)
    print("  route:", a["route"]["choice"], "p:", a["route"]["probabilities"].get(a["route"]["choice"]),
          "conf:", a["route"]["confidence"], "in_scope:", a["in_scope"]["noul"])

    print("== p3 router: today's tie case (熬夜后护肤急救步骤)")
    a = ev(session, {"focus_keyword": "熬夜后护肤急救步骤"}, ROUTER_QUESTIONS)
    top = sorted(a["route"]["probabilities"].items(), key=lambda kv: -kv[1])[:3]
    print("  route:", a["route"]["choice"], "conf:", a["route"]["confidence"],
          "in_scope:", a["in_scope"]["noul"], "top3:", top)

    boilerplate = "本页面最后更新于2024年3月。点击这里订阅我们的每周健康简报。广告合作请联系商务部门。"
    sents = sentences(boilerplate)
    opts = {f"s{i}": None for i in range(len(sents))}
    opts["none"] = "没有任何一句是可核验的实质性事实陈述"
    print("== p4 claim: boilerplate-only snippet")
    a = ev(session, {"topic": "防晒 每日涂抹", "search_result_title": "某站点", "sentences": sents},
           {"claim": {"type": "choice",
                      "instructions": "从搜索结果的句子中选出唯一一句最适合作为该选题的事实依据（claim）：它应当是具体的、可核验的事实陈述，并与选题直接相关。导航、版权、订阅、广告、日期、免责声明等样板文字不算。",
                      "criteria": opts}})
    print("  choice:", a["claim"]["choice"], "conf:", a["claim"]["confidence"])

    selected = ["夏季油性肌肤出油对策", "敏感肌染发前注意事项", "办公室久坐拉伸动作", "睡前放松呼吸练习"]
    state = {"candidate_topic": "油皮夏天怎么控油", "selected_topics": selected}
    print("== p5 diversity: candidate vs 4 selected (batched)")
    a = ev(session, state, diversity_questions(len(selected)))
    print("  probs:", {k: v["noul"] for k, v in a.items()})

    state2 = {"candidate_topic": selected[0], "selected_topics": ["油皮夏天怎么控油", selected[1], selected[2], selected[3]]}
    print("== p6 diversity: swapped direction (symmetry)")
    a = ev(session, state2, diversity_questions(len(state2["selected_topics"])))
    print("  probs:", {k: v["noul"] for k, v in a.items()})


if __name__ == "__main__":
    main()
