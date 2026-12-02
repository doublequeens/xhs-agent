from src.domain.models import DomainContext, RiskLevel
from src.domain.profiles import PROFILES
from src.domain.registry import get_domain_profile
from src.tools.typesafe_client import TypeSafeClient, TypeSafeError

DEFAULT_DOMAIN = "healthy_lifestyle"

# Semantic routing thresholds (validated in experiments/typesafe, see PROPOSAL.md):
# jev resolved 12/12 routing fixtures including every keyword-miss default, with
# confidences >= 0.74 on all in-scope cases.
SEMANTIC_MIN_CONFIDENCE = 0.7
# When jev doubts the keyword suits a mass-audience lifestyle account
# (in_scope < 0.6), clamp confidence so the existing domain-confirmation
# interrupt (fires below 0.65) asks the human instead of silently routing.
SEMANTIC_LOW_SCOPE_PROBABILITY = 0.6
SEMANTIC_LOW_SCOPE_CONFIDENCE_CAP = 0.6


def _risk_level_for_domain(domain: str) -> RiskLevel:
    return "low"


def _semantic_route_questions() -> dict[str, dict]:
    options: dict[str, str] = {}
    for domain_name, profile in PROFILES.items():
        for subdomain in profile.allowed_subdomains:
            options[f"{domain_name}/{subdomain}"] = (
                f"账号内容领域 {domain_name} 下的 {subdomain} 方向，"
                f"典型关键词：{'、'.join(profile.keyword_map[subdomain])}"
            )
    options["out_of_scope"] = (
        "不属于美容护肤、养生或健康生活方式内容账号的范畴"
        "（如疾病求医、财经、数码等）"
    )
    return {
        "route": {
            "type": "choice",
            "instructions": (
                "一个小红书内容账号收到用户输入的选题方向关键词，"
                "判断它属于哪个内容领域与子方向。"
                "选择最贴合的一个选项；如果都不贴合则选 out_of_scope。"
            ),
            "criteria": options,
        },
        "in_scope": {
            "type": "noul",
            "instructions": (
                "该关键词是否适合一个面向大众的美容护肤与生活方式内容账号制作图文？"
                "适合=是；涉及疾病求医、处方、诊疗等=否。"
            ),
        },
    }


def _semantic_route(
    keyword: str, client: TypeSafeClient
) -> DomainContext | None:
    """Ask the semantic client to route ``keyword``; None keeps current behavior.

    Falls back to the caller's deterministic behavior on API failure,
    out-of-scope or unknown choices, low confidence, or malformed answers.
    """
    if not keyword.strip():
        return None
    try:
        answers = client.evaluate(
            {"focus_keyword": keyword}, _semantic_route_questions()
        )
    except TypeSafeError:
        return None

    route = answers.get("route")
    if not isinstance(route, dict):
        return None
    choice = route.get("choice")
    confidence = route.get("confidence")
    if not isinstance(choice, str) or not isinstance(confidence, (int, float)):
        return None
    if choice == "out_of_scope" or confidence < SEMANTIC_MIN_CONFIDENCE:
        return None

    domain, _, subdomain = choice.partition("/")
    profile = PROFILES.get(domain)
    if profile is None or subdomain not in profile.allowed_subdomains:
        return None

    classification_confidence = round(min(max(float(confidence), 0.6), 0.95), 2)
    scope = answers.get("in_scope")
    scope_probability = (
        scope.get("noul") if isinstance(scope, dict) else None
    )
    if (
        not isinstance(scope_probability, (int, float))
        or float(scope_probability) < SEMANTIC_LOW_SCOPE_PROBABILITY
    ):
        classification_confidence = min(
            classification_confidence, SEMANTIC_LOW_SCOPE_CONFIDENCE_CAP
        )

    return DomainContext(
        domain=profile.domain,
        subdomain=subdomain,
        classification_source="semantic",
        classification_confidence=classification_confidence,
        profile_version=profile.version,
        risk_level=_risk_level_for_domain(profile.domain),
    )


def resolve_domain(
    domain: str | None,
    focus_keyword: str,
    subdomain: str | None = None,
    *,
    interactive: bool = True,
    typesafe_client: TypeSafeClient | None = None,
) -> DomainContext:
    keyword = (focus_keyword or "").casefold()

    if subdomain and not domain:
        raise ValueError("subdomain requires domain")

    if domain:
        profile = get_domain_profile(domain)
        if subdomain is not None:
            if subdomain not in profile.allowed_subdomains:
                allowed = ", ".join(profile.allowed_subdomains)
                raise ValueError(
                    f"Unsupported subdomain: {subdomain} for domain {domain}. "
                    f"Allowed subdomains: {allowed}"
                )
            return DomainContext(
                domain=profile.domain,
                subdomain=subdomain,
                classification_source="explicit",
                classification_confidence=1,
                profile_version=profile.version,
                risk_level=_risk_level_for_domain(profile.domain),
            )
        return DomainContext(
            domain=profile.domain,
            subdomain=profile.default_subdomain,
            classification_source="explicit_domain_default_subdomain",
            classification_confidence=0.85 if interactive else 1,
            profile_version=profile.version,
            risk_level=_risk_level_for_domain(profile.domain),
        )

    top_score = 0
    top_candidates: list[tuple[str, str]] = []

    for domain_name, profile in PROFILES.items():
        for subdomain, keywords in profile.keyword_map.items():
            score = sum(1 for candidate in keywords if candidate.casefold() in keyword)
            if score <= 0:
                continue
            if score > top_score:
                top_score = score
                top_candidates = [(domain_name, subdomain)]
            elif score == top_score:
                top_candidates.append((domain_name, subdomain))

    if not top_candidates:
        if typesafe_client is not None:
            semantic = _semantic_route(keyword, typesafe_client)
            if semantic is not None:
                return semantic
        profile = get_domain_profile(DEFAULT_DOMAIN)
        return DomainContext(
            domain=profile.domain,
            subdomain=profile.default_subdomain,
            classification_source="default",
            classification_confidence=0.5,
            profile_version=profile.version,
            risk_level=_risk_level_for_domain(profile.domain),
        )

    selected_domain, selected_subdomain = top_candidates[0]
    profile = get_domain_profile(selected_domain)
    confidence = min(0.8 + 0.05 * (top_score - 1), 0.95)
    if len(top_candidates) > 1:
        if typesafe_client is not None:
            semantic = _semantic_route(keyword, typesafe_client)
            if semantic is not None:
                return semantic
        confidence = 0.6

    return DomainContext(
        domain=profile.domain,
        subdomain=selected_subdomain,
        classification_source="inferred",
        classification_confidence=confidence,
        profile_version=profile.version,
        risk_level=_risk_level_for_domain(profile.domain),
    )
