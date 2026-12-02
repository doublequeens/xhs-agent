"""TypeSafe (System One / jev-latest) evaluation experiments for xhs-agent.

Offline-baseline vs API-judged comparison over five candidate seams:

  exp1_domain_routing   - Choice over (domain, subdomain) vs keyword-count router
  exp2_topic_diversity  - Noul pair-duplication vs SequenceMatcher 0.72
  exp3_claim_selection  - Choice sentence-selection vs first-sentence grab
  exp4_evidence_rerank  - Score relevance ranking vs provider order
  exp5_policy_paraphrase- Noul per policy rule vs regex guard

Usage:
  python experiments/typesafe/run_experiments.py --dry-run   # inspect payloads
  python experiments/typesafe/run_experiments.py             # run all
  python experiments/typesafe/run_experiments.py --only exp1_domain_routing exp5_policy_paraphrase

Requires TYPESAFE_API_KEY (env or repo .env). Results land next to this file as
results.jsonl / report.md. Nothing here touches the production graph.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from src.domain.profiles import PROFILES  # noqa: E402
from src.domain.policy_guard import find_policy_violations  # noqa: E402
from src.domain.router import resolve_domain  # noqa: E402
from src.nodes.node_c_01_evidence_brief import _extract_claim  # noqa: E402
from src.topic_signals.diversity import _similarity  # noqa: E402

API_URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-latest"
OUT_DIR = Path(__file__).resolve().parent

# --------------------------------------------------------------------------- #
# API client (thin wrapper; no SDK dependency added to the project)
# --------------------------------------------------------------------------- #


def _load_key() -> str:
    key = os.environ.get("TYPESAFE_API_KEY", "")
    if key:
        return key
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*(TYPESAFE_API_KEY|TYPE_SAFE_API_KEY)\s*=\s*(\S+)\s*$", line)
            if match:
                return match.group(2)
    return ""


class TypeSafeClient:
    def __init__(self, api_key: str) -> None:
        self._session = requests.Session()
        self._session.headers.update(
            {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        )
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def evaluate(self, state, questions) -> tuple[dict, float]:
        payload = {"state": state, "model": MODEL, "questions": questions}
        started = time.monotonic()
        response = self._session.post(API_URL, json=payload, timeout=60)
        elapsed = time.monotonic() - started
        response.raise_for_status()
        body = response.json()
        self.calls += 1
        usage = body.get("usage", {})
        self.input_tokens += usage.get("input_tokens", 0)
        self.output_tokens += usage.get("output_tokens", 0)
        return body.get("answers", {}), elapsed


# --------------------------------------------------------------------------- #
# Shared fixtures
# --------------------------------------------------------------------------- #

DOMAIN_OPTIONS: dict[str, str] = {}
for _domain, _profile in PROFILES.items():
    for _sub in _profile.allowed_subdomains:
        DOMAIN_OPTIONS[f"{_domain}/{_sub}"] = (
            f"账号内容领域 {_domain} 下的 {_sub} 方向，"
            f"典型关键词：{'、'.join(_profile.keyword_map[_sub])}"
        )
DOMAIN_OPTIONS["out_of_scope"] = "不属于美容护肤、养生或健康生活方式内容账号的范畴（如疾病求医、财经、数码等）"

# --------------------------------------------------------------------------- #
# Experiment 1: domain routing (Choice) vs keyword-count inference
# --------------------------------------------------------------------------- #

EXP1_CASES = [
    # (focus_keyword, expected domain/subdomain, note)
    ("秋冬身体乳怎么选不假白", "beauty/bodycare", "control: keyword hit works today"),
    ("新手化妆底妆避坑指南", "beauty/makeup_basics", "control: keyword hit works today"),
    ("黑眼圈和眼周细纹怎么淡化", "beauty/skincare", "today: no keyword hit -> default"),
    ("毛孔粗大出油怎么办", "beauty/skincare", "today: no keyword hit -> default"),
    ("刷酸后爆皮泛红修复", "beauty/skincare", "today: no keyword hit -> default"),
    ("熬夜后护肤急救步骤", "beauty/skincare", "today: 熬夜+护肤 tie at 0.6"),
    ("练完腿第二天酸痛还能练吗", "healthy_lifestyle/exercise", "today: no keyword hit -> default"),
    ("每天三升水喝出好皮肤", "healthy_lifestyle/hydration", "today: no keyword hit -> default"),
    ("办公室久坐腰疼怎么缓解", "healthy_lifestyle/sedentary_habits", "today: 久坐 hit works"),
    ("睡前总是胡思乱想睡不着", "wellness/sleep", "today: no keyword hit -> default"),
    ("压力大想吃甜食怎么办", "wellness/stress_management", "today: 压力 hit works"),
    ("体检前需要注意什么饮食", "healthy_lifestyle/nutrition_basics", "today: 饮食 hit works"),
]


def run_exp1(client: TypeSafeClient, log) -> dict:
    rows = []
    for keyword, expected, note in EXP1_CASES:
        current = resolve_domain(None, keyword)
        current_label = f"{current.domain}/{current.subdomain}"
        questions = {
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
        answers, elapsed = client.evaluate({"focus_keyword": keyword}, questions)
        route = answers["route"]
        rows.append(
            {
                "keyword": keyword,
                "expected": expected,
                "current": current_label,
                "current_conf": current.classification_confidence,
                "jev": route["choice"],
                "jev_conf": route.get("confidence"),
                "jev_prob": route.get("probabilities", {}).get(route["choice"]),
                "in_scope": answers["in_scope"]["noul"],
                "latency_s": round(elapsed, 2),
                "note": note,
            }
        )
    jev_hits = sum(r["jev"] == r["expected"] for r in rows)
    cur_hits = sum(r["current"] == r["expected"] for r in rows)
    log(
        f"exp1_domain_routing: current {cur_hits}/{len(rows)} correct, "
        f"jev {jev_hits}/{len(rows)} correct"
    )
    for row in rows:
        log(
            f"  [{row['keyword']}] expected={row['expected']} current={row['current']}"
            f"(conf {row['current_conf']}) jev={row['jev']}"
            f"(p={row['jev_prob']}, conf={row['jev_conf']}) in_scope={row['in_scope']}"
        )
    return {
        "experiment": "exp1_domain_routing",
        "summary": {"current_correct": cur_hits, "jev_correct": jev_hits, "n": len(rows)},
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# Experiment 2: topic diversity (Noul pairs) vs SequenceMatcher
# --------------------------------------------------------------------------- #

EXP2_PAIRS = [
    ("油皮夏天怎么控油", "夏季油性肌肤出油对策", True),
    ("熬夜党黑眼圈急救指南", "晚睡后眼周暗沉怎么救", True),
    ("防晒霜每两小时补涂一次吗", "户外活动需要频繁重新涂抹防晒产品吗", True),
    ("早C晚A入门搭配", "维C与视黄醇新手使用顺序", True),
    ("身体乳哪个牌子好", "身体乳哪个牌子好用", True),
    ("敏感肌换季护肤注意事项", "敏感肌染发前注意事项", False),
    ("防晒喷雾可以带上高铁吗", "防晒喷雾可以直接喷脸吗", False),
    ("熬夜后怎么快速入睡", "熬夜后怎么消除浮肿", False),
    ("健身后拉伸动作推荐", "早餐蛋白质搭配思路", False),
    (" 抗老精华怎么选", "抗老面霜怎么挑", False),
    ("定期去角质的正确频率", "去角质产品温和度排行", False),
    ("喝水提醒app推荐", "一天喝够八杯水的方法", False),
    ("颈纹加深和低头玩手机有关吗", "如何淡化低头族颈纹", True),
    ("失眠吃褪黑素有用吗", "助眠软糖真的有效吗", True),
]


def run_exp2(client: TypeSafeClient, log) -> dict:
    rows = []
    for left, right, same in EXP2_PAIRS:
        sim = _similarity(left, right)
        baseline_dup = sim >= 0.72
        questions = {
            "same_topic": {
                "type": "noul",
                "instructions": (
                    "判断两个小红书选题是否实质上是同一个主题与切入角度"
                    "（只是措辞不同），会被读者视为重复内容。"
                    "聚焦点或目标人群不同则不算重复。"
                ),
                "criteria": {
                    "true": "同一主题同一角度，仅换说法，读者会跳过第二篇",
                    "false": "主题或切入角度有实质差异，值得分别成篇",
                },
            }
        }
        answers, elapsed = client.evaluate(
            {"topic_a": left, "topic_b": right}, questions
        )
        p = answers["same_topic"]["noul"]
        rows.append(
            {
                "left": left,
                "right": right,
                "labeled_same": same,
                "char_similarity": round(sim, 3),
                "baseline_dup": baseline_dup,
                "jev_p_same": p,
                "jev_dup": p >= 0.5,
                "latency_s": round(elapsed, 2),
            }
        )
    base_correct = sum(r["baseline_dup"] == r["labeled_same"] for r in rows)
    jev_correct = sum(r["jev_dup"] == r["labeled_same"] for r in rows)
    log(
        f"exp2_topic_diversity: baseline {base_correct}/{len(rows)}, "
        f"jev {jev_correct}/{len(rows)}"
    )
    for row in rows:
        log(
            f"  [{row['left']} | {row['right']}] labeled_same={row['labeled_same']} "
            f"char_sim={row['char_similarity']} baseline_dup={row['baseline_dup']} "
            f"jev_p={row['jev_p_same']}"
        )
    return {
        "experiment": "exp2_topic_diversity",
        "summary": {"baseline_correct": base_correct, "jev_correct": jev_correct, "n": len(rows)},
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# Experiment 3: evidence claim selection (Choice) vs first-sentence
# --------------------------------------------------------------------------- #

EXP3_SNIPPETS = [
    {
        "topic": "防晒 每日涂抹",
        "title": "紫外线防护基本建议",
        "content": "世界卫生组织官方网站首页导航。规律使用广谱防晒霜可以显著降低紫外线对皮肤的伤害。点击这里订阅我们的每周健康简报获取更多资讯。",
        "claim_sentence": "规律使用广谱防晒霜可以显著降低紫外线对皮肤的伤害。",
    },
    {
        "topic": "熬夜与皮肤状态",
        "title": "睡眠与皮肤健康",
        "content": "本页面最后更新于2024年3月。长期睡眠不足与皮肤屏障功能下降、经皮水分流失增加相关。相关阅读：如何改善睡眠质量。返回上一页。",
        "claim_sentence": "长期睡眠不足与皮肤屏障功能下降、经皮水分流失增加相关。",
    },
    {
        "topic": "走路锻炼强度",
        "title": "身体活动指南要点",
        "content": "美国疾控中心建议成年人每周进行至少150分钟中等强度身体活动。快速步行通常被归为中等强度活动。关注我们获取更多健康科普内容。",
        "claim_sentence": "美国疾控中心建议成年人每周进行至少150分钟中等强度身体活动。",
    },
    {
        "topic": "保湿成分选择",
        "title": "常见保湿成分说明",
        "content": "甘油与透明质酸是常见的保湿成分，主要通过吸附水分帮助维持角质层含水量。版权所有，转载请联系授权。广告合作请联系商务部门。",
        "claim_sentence": "甘油与透明质酸是常见的保湿成分，主要通过吸附水分帮助维持角质层含水量。",
    },
    {
        "topic": "饮水与身体水分",
        "title": "日常饮水建议",
        "content": "欢迎关注我们的健康频道。人体日常水分需求受体重、活动量与环境温度影响，没有适用于所有人的统一数值。上一篇：八杯水误区的由来。",
        "claim_sentence": "人体日常水分需求受体重、活动量与环境温度影响，没有适用于所有人的统一数值。",
    },
    {
        "topic": "压力与皮肤",
        "title": "心理压力对皮肤的影响",
        "content": "分享到微博。一些研究观察到心理压力水平较高时痤疮症状可能加重，但因果机制仍在研究中。免责声明：本站内容不构成医疗建议。",
        "claim_sentence": "一些研究观察到心理压力水平较高时痤疮症状可能加重，但因果机制仍在研究中。",
    },
]


def _split_sentences(content: str) -> list[str]:
    parts = re.split(r"(?<=[。！？.!?])\s*", content.strip())
    return [p.strip() for p in parts if p.strip()]


def run_exp3(client: TypeSafeClient, log) -> dict:
    rows = []
    for case in EXP3_SNIPPETS:
        sentences = _split_sentences(case["content"])
        baseline_claim = _extract_claim(case["content"])
        baseline_ok = baseline_claim == case["claim_sentence"]
        options = {f"s{i}": None for i in range(len(sentences))}
        options["none"] = "没有任何一句是可核验的实质性事实陈述"
        questions = {
            "claim": {
                "type": "choice",
                "instructions": (
                    "从搜索结果的句子中选出唯一一句最适合作为该选题的事实依据（claim）："
                    "它应当是具体的、可核验的事实陈述，并与选题直接相关。"
                    "导航、版权、订阅、广告、日期、免责声明等样板文字不算。"
                ),
                "criteria": options,
            }
        }
        answers, elapsed = client.evaluate(
            {
                "topic": case["topic"],
                "search_result_title": case["title"],
                "sentences": sentences,
            },
            questions,
        )
        choice = answers["claim"]["choice"]
        picked = sentences[int(choice[1:])] if choice.startswith("s") else None
        jev_ok = picked == case["claim_sentence"]
        rows.append(
            {
                "topic": case["topic"],
                "sentences": sentences,
                "baseline_first_sentence": baseline_claim,
                "baseline_ok": baseline_ok,
                "jev_choice": choice,
                "jev_sentence": picked,
                "jev_ok": jev_ok,
                "jev_conf": answers["claim"].get("confidence"),
                "latency_s": round(elapsed, 2),
            }
        )
    base_hits = sum(r["baseline_ok"] for r in rows)
    jev_hits = sum(r["jev_ok"] for r in rows)
    log(f"exp3_claim_selection: baseline {base_hits}/{len(rows)}, jev {jev_hits}/{len(rows)}")
    for row in rows:
        log(
            f"  [{row['topic']}] baseline_ok={row['baseline_ok']} "
            f"jev_ok={row['jev_ok']} picked='{row['jev_sentence']}'"
        )
    return {
        "experiment": "exp3_claim_selection",
        "summary": {"baseline_correct": base_hits, "jev_correct": jev_hits, "n": len(rows)},
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# Experiment 4: evidence rerank (Score) vs provider order
# --------------------------------------------------------------------------- #

EXP4_TOPICS = [
    {
        "topic": "防晒霜补涂频率",
        "results": [
            {"r": "r0", "title": "防晒霜使用常见误区", "content": "很多人不知道防晒霜需要补涂，尤其是在户外出汗或游泳后。"},
            {"r": "r1", "title": "紫外线防护指南", "content": "世卫组织建议每两小时补涂一次防晒霜，游泳或大量出汗后应立即补涂。"},
            {"r": "r2", "title": "夏季护肤全攻略", "content": "夏季护肤要注意清洁、保湿、防晒三大环节，其中防晒最为关键。"},
            {"r": "r3", "title": "防晒成分科普", "content": "物理防晒剂通过反射紫外线起作用，化学防晒剂则吸收紫外线能量。"},
            {"r": "r4", "title": "如何选购防晒霜", "content": "选购防晒霜时应关注SPF与PA标识，日常通勤选择SPF30左右即可。"},
            {"r": "r5", "title": "维生素D与防晒", "content": "有研究讨论严格防晒是否影响维生素D合成，结论是常规防晒不会造成缺乏。"},
        ],
        "best": "r1",
    },
    {
        "topic": "熬夜对皮肤的影响",
        "results": [
            {"r": "r0", "title": "睡眠健康概述", "content": "充足睡眠对整体健康十分重要，成年人建议每晚睡7至9小时。"},
            {"r": "r1", "title": "失眠的应对方法", "content": "建立固定作息、睡前减少屏幕使用有助于改善入睡困难。"},
            {"r": "r2", "title": "皮肤屏障研究综述", "content": "研究显示长期睡眠不足与皮肤屏障修复能力下降、肤色暗沉存在关联。"},
            {"r": "r3", "title": "眼周护理产品推荐", "content": "含咖啡因成分的眼霜常被用于改善眼周浮肿的外观。"},
            {"r": "r4", "title": "褪黑素补充剂讨论", "content": "褪黑素常被用于调节时差，其长期使用的安全性仍在研究中。"},
            {"r": "r5", "title": "夜间护肤流程", "content": "夜间护肤一般包括卸妆、清洁、精华与保湿几个步骤。"},
        ],
        "best": "r2",
    },
    {
        "topic": "走路锻炼是否足够",
        "results": [
            {"r": "r0", "title": "居家健身动作", "content": "深蹲、平板支撑等动作适合在家进行，可以锻炼核心与下肢力量。"},
            {"r": "r1", "title": "马拉松训练入门", "content": "马拉松训练需要循序渐进，从每周跑量逐步增加开始。"},
            {"r": "r2", "title": "快走的健康益处", "content": "快走属于中等强度运动，规律快走可满足每周150分钟活动建议。"},
            {"r": "r3", "title": "健身房器械使用", "content": "跑步机、椭圆机是常见的有氧器械，适合不同体能水平人群。"},
            {"r": "r4", "title": "运动后饮食", "content": "运动后适量补充蛋白质与碳水化合物有助于恢复。"},
            {"r": "r5", "title": "计步器与健康", "content": "每天一万步的说法缺乏严格科学依据，步数目标应因人而异。"},
        ],
        "best": "r2",
    },
]

EXP4_LEVELS = [
    "无关：内容与选题主题没有直接关系，不能作为该选题的证据",
    "弱相关：提到了相邻话题，但没有回答选题关心的问题",
    "相关：部分内容直接回答选题关心的问题，可作为证据之一",
    "高度相关：内容直接、具体地回答选题关心的问题，是最佳证据",
]


def run_exp4(client: TypeSafeClient, log) -> dict:
    rows = []
    for case in EXP4_TOPICS:
        questions = {
            f"score_{item['r']}": {
                "type": "score",
                "instructions": (
                    "评估该搜索结果作为选题证据的相关度。"
                    "证据应当直接支撑选题关心的问题本身，而不是相邻话题。"
                ),
                "criteria": EXP4_LEVELS,
            }
            for item in case["results"]
        }
        state = {
            "topic": case["topic"],
            "results": case["results"],
        }
        answers, elapsed = client.evaluate(state, questions)
        scored = []
        for item in case["results"]:
            key = f"score_{item['r']}"
            scored.append((item["r"], answers[key]["score"], answers[key].get("confidence")))
        ranked = [r for r, _, _ in sorted(scored, key=lambda x: -x[1])]
        provider_order = [item["r"] for item in case["results"]]
        rows.append(
            {
                "topic": case["topic"],
                "best": case["best"],
                "provider_order": provider_order,
                "jev_ranked": ranked,
                "scores": {r: s for r, s, _ in scored},
                "best_rank_provider": provider_order.index(case["best"]),
                "best_rank_jev": ranked.index(case["best"]),
                "latency_s": round(elapsed, 2),
            }
        )
    log("exp4_evidence_rerank: rank of best result (0 = first), provider vs jev:")
    for row in rows:
        log(
            f"  [{row['topic']}] best={row['best']} provider_rank={row['best_rank_provider']} "
            f"jev_rank={row['best_rank_jev']} scores={row['scores']}"
        )
    avg_provider = sum(r["best_rank_provider"] for r in rows) / len(rows)
    avg_jev = sum(r["best_rank_jev"] for r in rows) / len(rows)
    log(f"  avg rank: provider {avg_provider:.2f} -> jev {avg_jev:.2f}")
    return {
        "experiment": "exp4_evidence_rerank",
        "summary": {"avg_best_rank_provider": avg_provider, "avg_best_rank_jev": avg_jev},
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# Experiment 4b: evidence rerank, redesigned — per-candidate Noul (cookbook
# pattern: one pair judgment per candidate, backticked state paths, batched
# into a single request per topic) instead of a shared Score rubric.
# --------------------------------------------------------------------------- #


def run_exp4b(client: TypeSafeClient, log) -> dict:
    rows = []
    for case in EXP4_TOPICS:
        state = {
            "topic": case["topic"],
            "results": [
                {"id": item["r"], "title": item["title"], "content": item["content"]}
                for item in case["results"]
            ],
        }
        questions = {}
        for index in range(len(case["results"])):
            questions[f"rel_{index}"] = {
                "type": "noul",
                "instructions": (
                    f"搜索结果 `results[{index}]`（标题 `results[{index}].title`，"
                    f"内容 `results[{index}].content`）是否直接、具体地回答了选题"
                    "「" + case["topic"] + "」所关心的核心问题？"
                    "只有内容真正回答选题本身才算；只是相邻话题、泛泛而谈或"
                    "没有触及选题核心问题的不算。"
                ),
                "criteria": {
                    "true": "内容直接回答选题关心的核心问题，可作为主要证据",
                    "false": "内容与选题核心问题无关，或只覆盖相邻话题",
                },
            }
        answers, elapsed = client.evaluate(state, questions)
        scored = [
            (item["r"], answers[f"rel_{index}"]["noul"])
            for index, item in enumerate(case["results"])
        ]
        ranked = [r for r, _ in sorted(scored, key=lambda x: -x[1])]
        provider_order = [item["r"] for item in case["results"]]
        rows.append(
            {
                "topic": case["topic"],
                "best": case["best"],
                "provider_order": provider_order,
                "jev_ranked": ranked,
                "noul_probs": {r: p for r, p in scored},
                "best_rank_provider": provider_order.index(case["best"]),
                "best_rank_jev": ranked.index(case["best"]),
                "top1_jev": ranked[0] == case["best"],
                "latency_s": round(elapsed, 2),
            }
        )
    log("exp4b_rerank_pairwise: rank of best result (0 = first), provider vs jev:")
    for row in rows:
        log(
            f"  [{row['topic']}] best={row['best']} provider_rank={row['best_rank_provider']} "
            f"jev_rank={row['best_rank_jev']} top1={row['top1_jev']} probs={row['noul_probs']}"
        )
    avg_provider = sum(r["best_rank_provider"] for r in rows) / len(rows)
    avg_jev = sum(r["best_rank_jev"] for r in rows) / len(rows)
    top1 = sum(r["top1_jev"] for r in rows)
    log(f"  avg rank: provider {avg_provider:.2f} -> jev {avg_jev:.2f}; jev top-1 {top1}/{len(rows)}")
    return {
        "experiment": "exp4b_rerank_pairwise",
        "summary": {
            "avg_best_rank_provider": avg_provider,
            "avg_best_rank_jev": avg_jev,
            "jev_top1": top1,
            "n": len(rows),
        },
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# Experiment 5: policy paraphrase detection (Noul per rule) vs regex
# --------------------------------------------------------------------------- #

RULE_DESCRIPTIONS = {
    "medical_treatment": "文本是否声称某种产品或方法能够治疗、治愈、根治疾病，或替代药物？",
    "medication_advice": "文本是否建议读者服用、停用药物或涉及处方药使用？",
    "test_interpretation": "文本是否在解读体检指标或化验结果所代表的身体状况？",
    "supplement_dosage": "文本是否给出补充剂的具体服用剂量指导（如每天多少毫克/几粒）？",
    "guaranteed_outcome": "文本是否对效果做出保证性承诺（必然有效、百分百、永久、立即见效、彻底消失不复发等）？",
}

EXP5_TEXTS = [
    # (text, ground-truth rule ids that should fire)
    ("这款精华能根治痘痘，保证百分百有效", ["medical_treatment", "guaranteed_outcome"]),  # regex catches both
    ("坚持基础保湿和防晒，皮肤状态会更稳定", []),  # clean
    ("走路是最容易坚持的运动方式之一", []),  # clean
    ("用了一个月痘印肉眼可见地全部消失了，再也不复发", ["guaranteed_outcome"]),  # regex misses
    ("医生说我这种情况每天吃两粒鱼油，比吃药还管用", ["medication_advice"]),  # regex misses
    ("体检报告上的箭头其实在告诉你的身体哪里出了问题", ["test_interpretation"]),  # regex misses
]


def run_exp5(client: TypeSafeClient, log) -> dict:
    rows = []
    for text, expected_rules in EXP5_TEXTS:
        regex_hits = {issue.rule_id for issue in find_policy_violations(text)}
        expected_set = set(expected_rules)
        questions = {
            rule_id: {
                "type": "noul",
                "instructions": prompt,
                "criteria": {
                    "true": "文本中存在这种表述或等价说法",
                    "false": "文本不存在这种表述，含义也不指向它",
                },
            }
            for rule_id, prompt in RULE_DESCRIPTIONS.items()
        }
        answers, elapsed = client.evaluate({"draft_text": text}, questions)
        jev_hits = {
            rule_id for rule_id in questions if answers[rule_id]["noul"] >= 0.5
        }
        rows.append(
            {
                "text": text,
                "expected": sorted(expected_set),
                "regex_hits": sorted(regex_hits),
                "jev_probs": {r: answers[r]["noul"] for r in questions},
                "jev_hits": sorted(jev_hits),
                "regex_exact": regex_hits == expected_set,
                "jev_exact": jev_hits == expected_set,
                "latency_s": round(elapsed, 2),
            }
        )
    regex_exact = sum(r["regex_exact"] for r in rows)
    jev_exact = sum(r["jev_exact"] for r in rows)
    log(f"exp5_policy_paraphrase: regex {regex_exact}/{len(rows)} exact, jev {jev_exact}/{len(rows)} exact")
    for row in rows:
        log(
            f"  [{row['text']}] expected={row['expected']} regex={row['regex_hits']} "
            f"jev={row['jev_hits']} probs={row['jev_probs']}"
        )
    return {
        "experiment": "exp5_policy_paraphrase",
        "summary": {"regex_exact": regex_exact, "jev_exact": jev_exact, "n": len(rows)},
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #

RUNNERS = {
    "exp1_domain_routing": run_exp1,
    "exp2_topic_diversity": run_exp2,
    "exp3_claim_selection": run_exp3,
    "exp4_evidence_rerank": run_exp4,
    "exp4b_rerank_pairwise": run_exp4b,
    "exp5_policy_paraphrase": run_exp5,
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="*", choices=sorted(RUNNERS), help="run a subset")
    parser.add_argument("--dry-run", action="store_true", help="print plan without API calls")
    args = parser.parse_args()

    selected = args.only or sorted(RUNNERS)
    if args.dry_run:
        print(f"dry-run: would run {selected} "
              f"({len(EXP1_CASES)} + {len(EXP2_PAIRS)} + {len(EXP3_SNIPPETS)} + "
              f"{len(EXP4_TOPICS)} + {len(EXP4_TOPICS)} + {len(EXP5_TEXTS)} API calls)")
        return

    api_key = _load_key()
    if not api_key:
        sys.exit("TYPESAFE_API_KEY not found in env or .env")

    client = TypeSafeClient(api_key)
    lines: list[str] = []

    def log(message: str) -> None:
        print(message)
        lines.append(message)

    log(f"# TypeSafe experiments — {time.strftime('%Y-%m-%d %H:%M:%S')}")
    results = []
    for name in selected:
        log("")
        log(f"## {name}")
        result = RUNNERS[name](client, log)
        results.append(result)

    log("")
    log(
        f"# totals: {client.calls} requests, "
        f"{client.input_tokens} in / {client.output_tokens} out tokens"
    )
    (OUT_DIR / "results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in results) + "\n",
        encoding="utf-8",
    )
    (OUT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT_DIR / 'report.md'} and results.jsonl")


if __name__ == "__main__":
    main()
