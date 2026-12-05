"""Configuration schema, defaults, major catalog, and persistence for OpportunityBot."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

DEFAULT_KINDS: list[dict[str, str]] = [
    {"id": "research", "label": "科研项目", "label_en": "Research", "group": "opportunity"},
    {"id": "internship", "label": "实习岗位", "label_en": "Internship", "group": "opportunity"},
    {"id": "fellowship", "label": "奖学金", "label_en": "Fellowship", "group": "opportunity"},
    {"id": "person", "label": "教授/学者", "label_en": "Faculty / Scholar", "group": "people_lab"},
    {"id": "lab", "label": "实验室", "label_en": "Lab", "group": "people_lab"},
]

DEFAULT_KIND_EN: dict[str, str] = {k["id"]: k["label_en"] for k in DEFAULT_KINDS}

MAJOR_CATALOG: list[dict[str, Any]] = [
    {"id": "cs_se", "name": "计算机科学 / 软件工程", "name_en": "Computer Science / Software Engineering", "keywords": {"software engineering": 8, "systems": 7, "internship": 7, "undergraduate research": 7, "实习": 7}},
    {"id": "ai_ds", "name": "人工智能 / 数据科学", "name_en": "AI / Data Science", "keywords": {"machine learning": 8, "data science": 8, "AI": 7, "research intern": 8, "数据分析": 7}},
    {"id": "ee", "name": "电子 / 电气工程", "name_en": "Electrical Engineering", "keywords": {"electrical engineering": 8, "embedded": 7, "hardware": 7, "robotics": 7, "实习": 7}},
    {"id": "me_aero", "name": "机械 / 航空航天工程", "name_en": "Mechanical / Aerospace Engineering", "keywords": {"mechanical engineering": 8, "aerospace": 8, "robotics": 7, "CAD": 6, "实习": 7}},
    {"id": "math_stat", "name": "数学 / 统计学", "name_en": "Mathematics / Statistics", "keywords": {"mathematics": 8, "statistics": 8, "quantitative": 7, "REU": 8, "科研": 7}},
    {"id": "physics_astro", "name": "物理 / 天文学", "name_en": "Physics / Astronomy", "keywords": {"physics": 8, "astronomy": 8, "astrophysics": 7, "summer research": 8, "REU": 7}},
    {"id": "chem_mat", "name": "化学 / 材料科学", "name_en": "Chemistry / Materials Science", "keywords": {"chemistry": 8, "materials science": 8, "laboratory": 7, "summer research": 8, "科研": 7}},
    {"id": "bio_neuro", "name": "生物 / 生命科学 / 神经科学", "name_en": "Biology / Life Sciences / Neuroscience", "keywords": {"biology": 8, "neuroscience": 8, "life sciences": 7, "wet lab": 7, "summer research": 8}},
    {"id": "med_ph", "name": "医学 / 公共卫生", "name_en": "Medicine / Public Health", "keywords": {"public health": 8, "clinical research": 8, "biomedical": 7, "epidemiology": 7, "实习": 7}},
    {"id": "econ", "name": "经济学", "name_en": "Economics", "keywords": {"economics": 8, "research assistant": 8, "econometrics": 7, "policy": 6, "实习": 7}},
    {"id": "fin_biz", "name": "金融 / 商科 / 管理学", "name_en": "Finance / Business / Management", "keywords": {"summer analyst": 8, "consulting": 8, "finance": 8, "business": 7, "实习": 8}},
    {"id": "psych_cog", "name": "心理学 / 认知科学", "name_en": "Psychology / Cognitive Science", "keywords": {"psychology": 8, "cognitive science": 8, "behavioral": 7, "research assistant": 8, "实验室": 7}},
    {"id": "linguistics", "name": "语言学", "name_en": "Linguistics", "keywords": {"linguistics": 8, "psycholinguistics": 7, "computational linguistics": 7, "language": 6, "科研": 7}},
    {"id": "soc_pol_law", "name": "社会学 / 政治学 / 法学", "name_en": "Sociology / Political Science / Law", "keywords": {"sociology": 8, "political science": 8, "law": 7, "public policy": 7, "实习": 7}},
    {"id": "hist_phil_lit", "name": "历史 / 哲学 / 文学", "name_en": "History / Philosophy / Literature", "keywords": {"history": 8, "philosophy": 8, "literature": 8, "humanities": 7, "fellowship": 7}},
    {"id": "comm_design_art", "name": "新闻传播 / 设计 / 艺术", "name_en": "Media / Design / Art", "keywords": {"media": 8, "design": 8, "journalism": 7, "UX": 7, "实习": 8}},
    {"id": "education", "name": "教育学", "name_en": "Education", "keywords": {"education": 8, "learning sciences": 7, "teaching": 6, "research": 7, "实习": 7}},
    {"id": "env_earth", "name": "环境科学 / 地球科学", "name_en": "Environmental / Earth Science", "keywords": {"environmental science": 8, "earth science": 8, "climate": 7, "fieldwork": 7, "科研": 7}},
    {"id": "other", "name": "其他（自定义）", "name_en": "Other (Custom)", "keywords": {}},
]

MAJOR_BY_ID: dict[str, dict[str, Any]] = {m["id"]: m for m in MAJOR_CATALOG}

DEFAULT_CONFIG: dict[str, Any] = {
    "project_name": "OpportunityBot",
    "subject_prefix": "[OpportunityBot]",
    "desktop_notify_enabled": True,
    "auto_check_enabled": True,
    "auto_search_enabled": True,
    "search_max_per_run": 15,
    "search_verify_top_n": 5,
    "daily_check_time": "08:00",
    "target_cycles": [],
    "language": "zh-CN",
    "timezone": "Asia/Shanghai",
    "upcoming_window_days": 14,
    "onboarding_completed": False,
    "selected_majors": [],
    "custom_major": "",
    "available_kinds": copy.deepcopy(DEFAULT_KINDS),
    "enabled_kinds": ["research", "internship", "fellowship", "person", "lab"],
    "include_keywords": {},
    "exclude_keywords": {},
    "high_weight_threshold": 7,
    "exclude_score_threshold": 6,
    "eligibility_flags": [
        {
            "id": "citizenship",
            "label": "[注意: 疑似限公民/绿卡]",
            "label_en": "[Notice: Citizenship / Green Card]",
            "keywords": ["US citizen", "U.S. citizen", "permanent resident", "green card", "citizenship required", "限美籍", "绿卡"],
            "pattern": r"\b(u\.?s\.?\s*citizens?\s*(only|or\s+permanent\s+residents?)|permanent\s+resident|green\s+card|citizenship\s+required)\b",
            "enabled": True,
            "severity": "warning",
        },
        {
            "id": "seniority",
            "label": "[注意: 疑似限高年级/研究生]",
            "label_en": "[Notice: Upper-Year / Graduate Only]",
            "keywords": ["rising junior", "senior only", "final year only", "PhD only", "graduate students only", "仅限大三", "仅限大四", "仅限研究生"],
            "pattern": r"\b(rising\s+juniors?|seniors?\s+only|final[\s-]year\s+only|phd\s+only|doctoral\s+students?\s+only|graduate\s+students?\s+only|penultimate\s+year)\b",
            "enabled": True,
            "severity": "warning",
        },
        {
            "id": "fee",
            "label": "[注意: 疑似收费项目]",
            "label_en": "[Notice: Fee-Paying Program]",
            "keywords": ["tuition fee", "program fee", "application fee", "self-funded", "fee-paying", "自费", "项目费"],
            "pattern": r"\b(tuition\s+fee|program\s+fee|application\s+fee|self[\s-]funded|fee[\s-]paying)\b",
            "enabled": True,
            "severity": "warning",
        },
        {
            "id": "nomination",
            "label": "[注意: 疑似需学校提名]",
            "label_en": "[Notice: Institutional Nomination]",
            "keywords": ["partner universities only", "institutional nomination", "校际提名", "合作院校"],
            "pattern": r"\b(partner\s+universit(y|ies)\s+only|institutional\s+nomination|nominated\s+by\s+(their|your)\s+home)\b",
            "enabled": True,
            "severity": "warning",
        },
    ],
    "region_weights": {
        "US-CA": 0,
        "US-NE": 0,
        "US-Other": 0,
        "China": 0,
        "HK": 0,
        "Europe": 0,
        "Remote": 0,
        "Other": 0,
    },
    "open_patterns": [
        r"applications?\s+(are\s+)?(now\s+)?open",
        r"apply\s+now",
        r"start\s+your\s+application",
        r"accepting\s+applications?",
        r"now\s+accepting",
        r"开放申请",
        r"开始报名",
    ],
    "closed_patterns": [
        r"applications?\s+(are\s+)?(now\s+)?closed",
        r"no\s+longer\s+accepting",
        r"deadline\s+has\s+passed",
        r"applications?\s+have\s+closed",
        r"申请已截止",
        r"报名已结束",
    ],
    "ignore_line_patterns": [
        r"^\s*Copyright\s+\d{4}.*$",
        r"^\s*\(c\)\s*\d{4}.*$",
        r"last\s+updated\s*[:：]\s*.*$",
        r"page\s+generated\s+in\s+\d+",
        r"^\s*cookie\s+(policy|settings|preferences)\s*$",
        r"^\s*skip\s+to\s+(main\s+)?content\s*$",
        r"\b[0-9a-f]{32,}\b",
    ],
    "digest": {
        "char_limit": 3000,
        "max_items_per_section": 10,
        "forbidden_chars": {
            "*": "星号",
            "#": "井号",
            "`": "反引号",
        },
        "require_sections": ["一、", "二、", "三、", "四、"],
    },
}


def keywords_for_majors(major_ids: list[str], custom_major: str = "") -> dict[str, int]:
    """Build suggested include_keywords from selected major IDs (and optional custom major)."""
    out: dict[str, int] = {}
    for mid in major_ids:
        entry = MAJOR_BY_ID.get(mid)
        if entry:
            for kw, wt in entry.get("keywords", {}).items():
                out[kw] = max(out.get(kw, 0), int(wt))
    if custom_major.strip():
        out[custom_major.strip()] = 8
    return out


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override into a copy of base."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if (
            key in result
            and isinstance(result[key], dict)
            and isinstance(value, dict)
            and key not in ("include_keywords", "exclude_keywords", "region_weights", "forbidden_chars")
        ):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def config_path(data_dir: Path) -> Path:
    return data_dir / "config.json"


def load_config(data_dir: Path) -> dict[str, Any]:
    path = config_path(data_dir)
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    raw = json.loads(path.read_text(encoding="utf-8"))
    cfg = deep_merge(DEFAULT_CONFIG, raw)
    return normalize_config(cfg)


def normalize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Ensure keyword weights, kinds, eligibility flags, and schedule fields have valid types."""
    # Strip any legacy email/wechat/relay fields cleanly
    for legacy_key in ("notifications", "recipient_email", "relay_url", "relay_key"):
        cfg.pop(legacy_key, None)

    cfg["desktop_notify_enabled"] = bool(cfg.get("desktop_notify_enabled", True))
    cfg["auto_check_enabled"] = bool(cfg.get("auto_check_enabled", True))
    cfg["auto_search_enabled"] = bool(cfg.get("auto_search_enabled", True))
    cfg["search_max_per_run"] = max(1, min(50, int(cfg.get("search_max_per_run", 15))))
    cfg["search_verify_top_n"] = max(0, min(15, int(cfg.get("search_verify_top_n", 5))))
    t_str = str(cfg.get("daily_check_time") or "08:00").strip()
    if not re.match(r"^(?:[01]\d|2[0-3]):[0-5]\d$", t_str):
        t_str = "08:00"
    cfg["daily_check_time"] = t_str

    inc = cfg.get("include_keywords") or {}
    if isinstance(inc, list):
        inc = {str(x["keyword"]).strip(): int(x.get("weight", 5)) for x in inc if x.get("keyword")}
    cfg["include_keywords"] = {
        str(k).strip(): max(1, min(10, int(v)))
        for k, v in inc.items()
        if str(k).strip()
    }

    exc = cfg.get("exclude_keywords") or {}
    if isinstance(exc, list):
        exc = {str(x["keyword"]).strip(): int(x.get("weight", 5)) for x in exc if x.get("keyword")}
    cfg["exclude_keywords"] = {
        str(k).strip(): max(1, min(10, int(v)))
        for k, v in exc.items()
        if str(k).strip()
    }

    rw = cfg.get("region_weights") or {}
    cfg["region_weights"] = {str(k).strip(): int(v) for k, v in rw.items() if str(k).strip()}

    lang_raw = str(cfg.get("language") or "zh-CN").strip()
    cfg["language"] = "en" if lang_raw.lower().startswith("en") else "zh-CN"

    avail = cfg.get("available_kinds") or copy.deepcopy(DEFAULT_KINDS)
    seen_ids = set()
    cleaned_kinds = []
    for item in avail:
        if isinstance(item, str):
            kid = item.strip()
            entry = {
                "id": kid,
                "label": kid,
                "label_en": DEFAULT_KIND_EN.get(kid, kid),
                "group": "people_lab" if kid in ("person", "lab") else "opportunity",
            }
        else:
            kid = str(item.get("id", "")).strip()
            entry = {
                "id": kid,
                "label": str(item.get("label") or kid).strip(),
                "label_en": str(item.get("label_en") or DEFAULT_KIND_EN.get(kid) or item.get("label") or kid).strip(),
                "group": str(item.get("group") or ("people_lab" if kid in ("person", "lab") else "opportunity")),
            }
        if kid and kid not in seen_ids:
            seen_ids.add(kid)
            cleaned_kinds.append(entry)
    cfg["available_kinds"] = cleaned_kinds

    enabled = [str(k).strip() for k in (cfg.get("enabled_kinds") or []) if str(k).strip()]
    for ek in enabled:
        if ek not in seen_ids:
            seen_ids.add(ek)
            cfg["available_kinds"].append(
                {
                    "id": ek,
                    "label": ek,
                    "label_en": DEFAULT_KIND_EN.get(ek, ek),
                    "group": "people_lab" if ek in ("person", "lab") else "opportunity",
                }
            )
    cfg["enabled_kinds"] = enabled

    default_flag_en = {f["id"]: f.get("label_en", f["label"]) for f in DEFAULT_CONFIG["eligibility_flags"]}
    norm_flags = []
    for f in cfg.get("eligibility_flags") or []:
        kws = f.get("keywords") or []
        if isinstance(kws, str):
            kws = [x.strip() for x in kws.replace("，", ",").split(",") if x.strip()]
        else:
            kws = [str(x).strip() for x in kws if str(x).strip()]
        fid = str(f.get("id") or f"rule_{len(norm_flags)}").strip()
        lbl = str(f.get("label") or "[注意: 资格提示]").strip()
        norm_flags.append(
            {
                "id": fid,
                "label": lbl,
                "label_en": str(f.get("label_en") or default_flag_en.get(fid) or lbl).strip(),
                "keywords": kws,
                "pattern": str(f.get("pattern") or "").strip(),
                "enabled": bool(f.get("enabled", True)),
                "severity": str(f.get("severity") or "warning"),
            }
        )
    cfg["eligibility_flags"] = norm_flags

    cfg["selected_majors"] = [str(m).strip() for m in (cfg.get("selected_majors") or []) if str(m).strip()]
    cfg["custom_major"] = str(cfg.get("custom_major") or "").strip()
    cfg["upcoming_window_days"] = max(1, int(cfg.get("upcoming_window_days", 14)))
    cfg["high_weight_threshold"] = max(1, int(cfg.get("high_weight_threshold", 7)))
    cfg["exclude_score_threshold"] = max(1, int(cfg.get("exclude_score_threshold", 6)))
    cfg["onboarding_completed"] = bool(cfg.get("onboarding_completed", False))
    return cfg


def save_config(data_dir: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    data_dir.mkdir(parents=True, exist_ok=True)
    normalized = normalize_config(deep_merge(DEFAULT_CONFIG, cfg))
    config_path(data_dir).write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return normalized


def get_kind_group(cfg: dict[str, Any], kind: str) -> str:
    for item in cfg.get("available_kinds", []):
        if item.get("id") == kind:
            return item.get("group", "opportunity")
    return "people_lab" if kind in ("person", "lab") else "opportunity"
