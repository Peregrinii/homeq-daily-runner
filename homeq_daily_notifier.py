#!/usr/bin/env python3
import argparse
import ctypes
import json
import math
import os
import sys
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests

SEARCH_URL = "https://www.homeq.se/api/v3/search"
APPLICATION_URL = "https://api.homeq.se/api/v4/applications"
LOGIN_URLS = []
VERIFY_URL = "https://api.homeq.se/api/v1/user/token/verify"
AUTH_RELOGIN_REQUIRED = "AUTH_RELOGIN_REQUIRED"

GEO_FILTER_CACHE_FILE = "geo_filter_cache.json"
GEO_FILTER_TTL_SECONDS = 24 * 60 * 60
GEO_FILTER_TIMEOUT_SECONDS = 6
POSITIVE_FEATURE_PATTERNS = [
    (re.compile(r"\bbalkong\b", re.IGNORECASE), "balkong_uteplats"),
    (re.compile(r"\buteplats\b", re.IGNORECASE), "uteplats"),
    (re.compile(r"nyrenoverad", re.IGNORECASE), "nyrenoverad"),
    (re.compile(r"diskmaskin", re.IGNORECASE), "diskmaskin"),
    (re.compile(r"tv\u00e4ttmaskin", re.IGNORECASE), "tvattmaskin"),
    (re.compile(r"\bhiss\b", re.IGNORECASE), "hiss"),
    (re.compile(r"bredband", re.IGNORECASE), "bredband"),
    (re.compile(r"n\u00e4ra\s+kollektivtrafik", re.IGNORECASE), "nara_kollektivtrafik"),
    (re.compile(r"varmhyra", re.IGNORECASE), "varmhyra_inkluderat"),
    (re.compile(r"el\s+inkluderat", re.IGNORECASE), "varmhyra_inkluderat"),
]

NEGATIVE_FEATURE_PATTERNS = [
    (re.compile(r"korttidskontrakt", re.IGNORECASE), "korttidskontrakt"),
    (re.compile(r"rivningskontrakt", re.IGNORECASE), "rivningskontrakt"),
    (re.compile(r"tidsbegr\u00e4nsat", re.IGNORECASE), "tidsbegransat"),
    (re.compile(r"endast\s+\d+\s+m\u00e5nader", re.IGNORECASE), "short_term_only"),
    (re.compile(r"utan\s+besittningsskydd", re.IGNORECASE), "uten_besittningsskydd"),
    (re.compile(r"renoveringsobjekt", re.IGNORECASE), "renoveringsobjekt"),
]


class _CredentialError(Exception):
    pass


def _windows_credential_manager_password(target: str) -> Optional[str]:
    if os.name != "nt":
        return None

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    class CREDENTIAL_ATTRIBUTEW(ctypes.Structure):
        _fields_ = [
            ("Keyword", ctypes.c_wchar_p),
            ("Flags", ctypes.c_uint32),
            ("ValueSize", ctypes.c_uint32),
            ("Value", ctypes.c_void_p),
        ]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", ctypes.c_uint32),
            ("Type", ctypes.c_uint32),
            ("TargetName", ctypes.c_wchar_p),
            ("Comment", ctypes.c_wchar_p),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", ctypes.c_uint32),
            ("CredentialBlob", ctypes.c_void_p),
            ("Persist", ctypes.c_uint32),
            ("AttributeCount", ctypes.c_uint32),
            ("Attributes", ctypes.POINTER(CREDENTIAL_ATTRIBUTEW)),
            ("TargetAlias", ctypes.c_wchar_p),
            ("UserName", ctypes.c_wchar_p),
        ]

    advapi = ctypes.WinDLL("Advapi32", use_last_error=True)
    cred_read = advapi.CredReadW
    cred_free = advapi.CredFree

    cred_read.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    cred_read.restype = ctypes.c_bool
    cred_free.argtypes = [ctypes.c_void_p]

    CRED_TYPE_GENERIC = 0x1
    p_cred = ctypes.c_void_p()

    ok = cred_read(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p_cred))
    if not ok:
        return None

    try:
        cred = ctypes.cast(p_cred, ctypes.POINTER(CREDENTIALW)).contents
        if not cred.CredentialBlobSize or not cred.CredentialBlob:
            return ""
        raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        for encoding in ("utf-8", "utf-16-le", "utf-16"):
            try:
                return raw.decode(encoding).rstrip("\x00")
            except Exception:
                continue
        return None
    finally:
        cred_free(p_cred)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _http_error_details(exc: Exception, fallback_url: str, fallback_method: str = "POST") -> str:
    req = getattr(exc, "request", None)
    method = getattr(req, "method", fallback_method).upper()
    url = getattr(req, "url", fallback_url)
    if isinstance(exc, requests.Timeout):
        return f"{method} {url} timeout ({type(exc).__name__})"

    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    if status is not None:
        return f"{method} {url} http_{status} ({type(exc).__name__})"
    return f"{method} {url} {type(exc).__name__}"


def _make_request(
    method: str,
    url: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
    headers: Optional[Dict[str, str]] = None,
    retry_get_once: bool = False,
) -> requests.Response:
    headers = headers or {"user-agent": "homeq-notifier/1.2"}
    request_kwargs = {"timeout": timeout, "headers": headers}
    if json_body is not None:
        request_kwargs["json"] = json_body

    try:
        r = requests.request(method, url, **request_kwargs)
        r.raise_for_status()
        return r
    except requests.Timeout:
        if method.upper() == "GET" and retry_get_once:
            time.sleep(2)
            r = requests.request(method, url, **request_kwargs)
            r.raise_for_status()
            return r
        raise
    except requests.RequestException:
        raise
def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)


def read_state(state_dir: Path) -> Dict[str, Any]:
    state_path = state_dir / "state.json"
    return load_json(
        state_path,
        {
            "seen": [],
            "last_run": None,
        },
    )


def write_state(state_dir: Path, state: Dict[str, Any]) -> None:
    state_path = state_dir / "state.json"
    save_json(state_path, state)



def _load_applied_ids(state_dir: Path) -> Set[str]:
    log_path = state_dir / "applied_log.jsonl"
    if not log_path.exists():
        return set()

    applied: Set[str] = set()
    try:
        with log_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue

                if not isinstance(row, dict):
                    continue

                listing_id = str(row.get("listing_id") or row.get("id") or "").strip()
                if not listing_id:
                    continue

                result = row.get("result")
                if isinstance(result, dict) and bool(result.get("ok")) is False:
                    continue
                applied.add(listing_id)
    except OSError:
        return set()

    return applied
def append_log(state_dir: Path, item: Dict[str, Any]) -> None:
    log_path = state_dir / "applied_log.jsonl"
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False))
        f.write("\n")


def normalize_text(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def normalize_municipality_name(value: Optional[str]) -> str:
    normalized = normalize_text(value)
    if normalized.endswith(" kommun"):
        normalized = normalized[:-len(" kommun")].strip()
    if normalized.endswith("s"):
        normalized = normalized[:-1].strip()
    return normalized


def to_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def get_list(cfg: Dict[str, Any], path: str, default: List[str]) -> List[str]:
    cur = cfg
    for key in path.split("."):
        cur = cur.get(key, {}) if isinstance(cur, dict) else {}
    if isinstance(cur, list):
        return [str(x).strip() for x in cur if str(x).strip()]
    return list(default)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def in_list_casefold(value: Optional[str], allowed: Iterable[str]) -> bool:
    v = normalize_text(value)
    return any(v == str(a).strip().lower() for a in allowed)


def includes_any(value: Optional[str], needles: Iterable[str]) -> bool:
    v = normalize_text(value)
    return any(n.lower() in v for n in needles)


def parse_datetime_to_timestamp(value: Any) -> Optional[float]:
    if value is None:
        return None

    if isinstance(value, (int, float)):
        try:
            ts = float(value)
            if ts > 1e12:
                ts = ts / 1000.0
            return ts
        except Exception:
            return None

    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            pass

    return None


def get_most_recent_publication_ts(item: Dict[str, Any]) -> Optional[float]:
    for key in ("published_at", "publication_at", "created_at", "created", "publication_date"):
        ts = parse_datetime_to_timestamp(item.get(key))
        if ts is not None:
            return ts
    return None


def get_area_name(item: Dict[str, Any]) -> str:
    for key in ("municipality", "city", "neighborhood", "area_name", "district"):
        val = normalize_text(item.get(key))
        if val:
            return val
    return ""


def get_address(item: Dict[str, Any]) -> str:
    for key in ("address", "street", "address_name", "location"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""



def get_listing_area(item: Dict[str, Any]) -> Optional[float]:
    for key in ("size", "sqm", "living_area", "boyta", "floor_area", "area"):
        value = item.get(key)
        if isinstance(value, dict):
            for nested_key in ("value", "size", "sqm", "living_area", "boyta", "floor_area", "area"):
                nested_value = to_float(value.get(nested_key))
                if nested_value is not None:
                    return nested_value
            continue
        parsed = to_float(value)
        if parsed is not None:
            return parsed
    return None

def _detect_text_features(text: str, include_patterns, exclude_patterns):
    normalized = (text or "").lower()
    matched_rules: List[str] = []
    rejected_rules: List[str] = []
    score_delta = 0.0

    for pattern, rule in include_patterns:
        if pattern.search(normalized):
            matched_rules.append(rule)
            score_delta += 2.0

    for pattern, rule in exclude_patterns:
        if pattern.search(normalized):
            rejected_rules.append(rule)
            score_delta -= 3.0

    return score_delta, matched_rules, rejected_rules


def build_payload(item: Dict[str, Any], cfg: Dict[str, Any], index: int) -> Dict[str, Any]:
    raw = item.get("references") or {}
    object_ad = item.get("id")
    def _coerce_id(value: Any) -> Any:
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    msg_t = ((cfg.get("message") or {}).get("template") or "").strip()
    data = {
        "title": item.get("title") or "",
        "city": item.get("city") or "",
        "rent": item.get("rent") if item.get("rent") is not None else "",
        "rooms": item.get("rooms") if item.get("rooms") is not None else "",
        "area": get_listing_area(item),
    }
    try:
        msg = msg_t.format(**data)
    except Exception:
        msg = f"Hej! Jag söker en lägenhet: {data['title']} i {data['city']}"

    estate = item.get("estate") or raw.get("estate")
    apartment_id = raw.get("apartment")
    office = raw.get("office")
    company_id = raw.get("company")

    payload = {
        "message": msg,
        "object_ad": _coerce_id(object_ad),
        "estate": estate,
        "estate_id": _coerce_id(estate),
        "office": office,
        "office_id": _coerce_id(office),
        "apartment_id": _coerce_id(apartment_id),
        "company_id": _coerce_id(company_id),
        "source": "agent_daily_script",
        "references": raw,
        "ad_id": _coerce_id(object_ad),
        "entity": {
            "id": _coerce_id(object_ad),
            "type": "listing",
        },
    }
    if index == 0:
        payload["_meta"] = {
            "search_index": index + 1,
            "selected_from": "homeq_daily_notifier",
        }
    return payload


def apply_to_homeq(payload: Dict[str, Any], token: str) -> Dict[str, Any]:
    if "--live-run" not in sys.argv:
        return {
            "ok": False,
            "status": "SKIPPED_DRY_RUN",
            "status_code": None,
            "endpoint": None,
            "response": None,
        }

    headers = {
        "authorization": f"JWT {token}",
        "content-type": "application/json",
        "user-agent": "homeq-notifier/1.2",
    }
    try:
        r = requests.post(APPLICATION_URL, json=payload, headers=headers, timeout=30)
        status_code = r.status_code
        ok = 200 <= status_code < 300
        try:
            rjson = r.json()
        except Exception:
            rjson = r.text
        return {
            "ok": bool(ok),
            "status": f"http_{status_code}",
            "status_code": status_code,
            "endpoint": APPLICATION_URL,
            "response": rjson,
        }
    except requests.RequestException as e:
        return {
            "ok": False,
            "status": "network_error",
            "status_code": None,
            "endpoint": APPLICATION_URL,
            "response": {"error": str(e)},
        }

def _get_password(account_cfg: Dict[str, Any]) -> Optional[str]:
    password = _windows_credential_manager_password("HomeQDailyRunner")
    if isinstance(password, str) and password.strip():
        return password
    return None


def _read_browser_storage_file(path: Optional[str]) -> Optional[Any]:
    if not path:
        return None
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return None
    try:
        with p.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _extract_value_from_storage(payload: Any, key: str) -> Optional[str]:
    if isinstance(payload, dict):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
        for alt_key in ("data", "items", "values"):
            container = payload.get(alt_key)
            if isinstance(container, list):
                for item in container:
                    if not isinstance(item, dict):
                        continue
                    if item.get("name") == key or item.get("key") == key:
                        v = item.get("value")
                        if isinstance(v, str) and v.strip():
                            return v
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            if item.get("name") == key or item.get("key") == key:
                v = item.get("value")
                if isinstance(v, str) and v.strip():
                    return v
    return None


def _load_browser_storage_token(cfg: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    account_cfg = cfg.get("account") or {}
    candidates = []
    cfg_path = account_cfg.get("browser_storage_path")
    if isinstance(cfg_path, str) and cfg_path.strip():
        candidates.append(cfg_path)

    env_path = os.getenv("HOMEQ_BROWSER_STORAGE_PATH")
    if env_path:
        candidates.append(env_path)

    candidates.append(r"C:\tmp\homeq_browser_storage.json")
    candidates.append(r"C:\tmp\homeq_runner_state\token_cache.json")

    seen: Set[str] = set()
    token = None
    device_id = None
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        payload = _read_browser_storage_file(path)
        if not isinstance(payload, (dict, list)): 
            continue
        token = _extract_value_from_storage(payload, "token")
        device_id = _extract_value_from_storage(payload, "homeq.device.id")
        if token:
            break

    return token, device_id


def _verify_token(token: str, device_id: Optional[str] = None) -> int:
    headers = {
        "content-type": "application/json",
        "user-agent": "homeq-notifier/1.2",
        "authorization": f"JWT {token}",
    }
    if device_id:
        headers["x-device-id"] = device_id

    try:
        r = requests.post(VERIFY_URL, headers=headers, json={"token": token}, timeout=30)
        return int(r.status_code)
    except requests.RequestException:
        return 0



def _read_local_token_file(path: str = r"C:\tmp\homeq_token.txt") -> Optional[str]:
    p = Path(path)
    if not p.exists() or not p.is_file():
        return None
    try:
        content = p.read_text(encoding="utf-8")
    except Exception:
        return None
    token = "".join((content or "").replace("\ufeff", "").split())
    return token if token else None

def load_token(state_dir: Path, cfg: Dict[str, Any], force_login: bool = False) -> Optional[str]:
    del force_login
    local_token = _read_local_token_file()
    if local_token:
        return local_token
    cache_path = state_dir / "token_cache.json"
    cache = load_json(cache_path, {})
    token = cache.get("token") if isinstance(cache, dict) else None
    acquired = cache.get("acquired_at") if isinstance(cache, dict) else None

    if token and acquired:
        if cache.get("ttl_seconds"):
            try:
                acquired_dt = datetime.fromisoformat(acquired)
                now = datetime.now(timezone.utc)
                if acquired_dt.tzinfo is None:
                    acquired_dt = acquired_dt.replace(tzinfo=timezone.utc)
                ttl = int(cache.get("ttl_seconds", 0))
                if (now - acquired_dt).total_seconds() < ttl:
                    return token
            except Exception:
                pass
        else:
            return token

    token, _ = _load_browser_storage_token(cfg)
    if not token:
        return None

    return token


def format_float(value: Optional[float], precision: int = 2) -> str:
    if value is None:
        return "-"
    return f"{value:.{precision}f}" if isinstance(value, float) else str(value)


def print_candidates_table(candidates: List[Dict[str, Any]]) -> None:
    headers = [
        "score",
        "address",
        "area",
        "rent",
        "sqm",
        "rent_per_sqm",
        "published_at",
        "selection_method",
        "matched_rules",
        "rejected_rules",
    ]

    rows = []
    for item in candidates:
        pub = "-"
        if item.get("publication_ts") is not None:
            try:
                pub = datetime.fromtimestamp(item["publication_ts"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pub = str(item["publication_ts"])

        rows.append(
            [
                f"{item.get('score', 0):.2f}",
                item.get("address") or "-",
                item.get("area_name") or "-",
                format_float(item.get("rent"), 0),
                format_float(item.get("area"), 1),
                format_float(item.get("rent_per_sqm"), 2),
                pub,
                item.get("selection_method") or "-",
                ",".join(item.get("matched_rules", [])),
                ",".join(item.get("rejected_rules", [])),
            ]
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))

    fmt = "  ".join("{:>%d}" % w for w in widths)
    print(fmt.format(*headers))
    print(fmt.format(*["-" * w for w in widths]))
    for row in rows:
        print(fmt.format(*[str(x) for x in row]))


def _extract_ads(payload: Any) -> List[Dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if not isinstance(payload, dict):
        return []

    for key in ("data", "results", "listings", "ads", "items", "objects"):
        value = payload.get(key)
        if isinstance(value, list):
            return [x for x in value if isinstance(x, dict)]

    return []

def _has_keyword(value: str, keywords: Iterable[str]) -> bool:
    normalized = normalize_text(value)
    if not normalized:
        return False
    for keyword in keywords:
        if keyword and keyword.lower() in normalized:
            return True
    return False

def main_v2(
    cfg: Dict[str, Any],
    token: str,
    top_n: int,
    seen: Set[str],
    *,
    diagnostic: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    filters = cfg.get("filters", {})
    selection = cfg.get("selection", {})
    request_cfg = cfg.get("request", {}).get("body", {})
    search_cfg = cfg.get("search", {})
    max_pages = int(search_cfg.get("max_pages", 1))
    if max_pages < 1:
        max_pages = 1

    headers = {
        "user-agent": "homeq-notifier/1.2",
        "authorization": f"JWT {token}",
        "content-type": "application/json",
    }

    exclude_neighborhood = get_list(filters, "exclude_neighborhood_keywords", [])
    include_keywords = get_list(filters, "include_keywords", [])

    min_rooms = _to_int(filters.get("min_rooms"), 0)
    max_rooms = _to_int(filters.get("max_rooms"), 0)
    min_area = to_float(filters.get("min_area"))
    max_area = to_float(filters.get("max_area"))
    min_rent = to_float(filters.get("min_rent"))
    max_rent = to_float(filters.get("max_rent"))
    target_rooms = to_float(selection.get("target_rooms"))
    target_area = to_float(selection.get("target_area"))
    max_rent_per_sqm = to_float(cfg.get("max_rent_per_sqm"))
    require_known_area = bool(cfg.get("require_known_area", False))

    zone_a_municipalities = {
        "göteborg",
        "gothenburg",
        "mölndal",
        "molndal",
        "partille",
        "öckerö",
        "ockerö",
    }
    zone_a_overlap_places = {
        "mölnlycke",
        "kungälv",
        "kungalv",
        "bohus",
        "surte",
        "lindome",
        "kållered",
        "kallered",
    }
    zone_b_excluded = {
        "lerum",
        "härryda",
        "harrda",
        "kungsbacka",
        "alingsås",
        "alingsas",
    }

    raw_request = request_cfg.copy() if isinstance(request_cfg, dict) else {}
    if not isinstance(raw_request, dict):
        raw_request = {}

    raw_candidates: List[Dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        page_request = dict(raw_request)
        page_request["page"] = page

        payload = None
        for method in ("POST", "GET"):
            try:
                if method == "GET":
                    r = _make_request(method, SEARCH_URL, headers=headers)
                else:
                    r = _make_request(method, SEARCH_URL, headers=headers, json_body=page_request)
                try:
                    payload = r.json()
                except Exception:
                    payload = []
                break
            except requests.RequestException:
                payload = None
                continue

        if not payload:
            continue
        raw_candidates.extend(_extract_ads(payload))

    def _text_value(value: Any) -> str:
        if isinstance(value, str):
            return normalize_text(value)
        if isinstance(value, dict):
            parts = []
            for key in ("name", "address", "city", "municipality", "district", "neighborhood", "text"):
                part = value.get(key)
                if isinstance(part, str):
                    parts.append(part)
            return normalize_text(" ".join(parts))
        return ""

    def _contains_any(value: str, needles: Set[str]) -> bool:
        return any((needle and needle in value) for needle in needles)

    candidates: List[Dict[str, Any]] = []
    processed_ids: Set[str] = set()
    rejected_samples: List[Dict[str, Any]] = []
    after_dedupe_seen = 0
    under_8500 = 0
    zone_a_matched = 0
    location_unknown = 0
    after_area = 0
    after_max_rent = 0
    after_sqm = 0
    after_rooms = 0

    def _record_reject(row_id: str, rent_v: Any, area_v: Any, rooms_v: Any, reason: str) -> None:
        if diagnostic and len(rejected_samples) < 10:
            rejected_samples.append(
                {
                    "id": row_id,
                    "rent": rent_v,
                    "area": area_v,
                    "sqm": area_v,
                    "rooms": rooms_v,
                    "reason": reason,
                }
            )

    for ad in raw_candidates:
        listing_id = str(ad.get("id") or ad.get("object_ad") or ad.get("ad_id") or "")
        if not listing_id:
            _record_reject(
                listing_id or "<no-id>",
                to_float(ad.get("rent")),
                get_listing_area(ad),
                to_float(ad.get("rooms")),
                "seen_or_no_id",
            )
            continue
        if listing_id in processed_ids:
            _record_reject(listing_id, to_float(ad.get("rent")), get_listing_area(ad), to_float(ad.get("rooms")), "seen_or_no_id")
            continue
        if listing_id in seen:
            _record_reject(
                listing_id,
                to_float(ad.get("rent")),
                get_listing_area(ad),
                to_float(ad.get("rooms")),
                "already_applied",
            )
            continue
        processed_ids.add(listing_id)
        after_dedupe_seen += 1
        rent = to_float(ad.get("rent"))
        area = get_listing_area(ad)
        rooms = to_float(ad.get("rooms"))
        municipality = normalize_municipality_name(ad.get("municipality") or "")
        city = normalize_text(ad.get("city") or "")
        neighborhood = normalize_text(ad.get("neighborhood") or ad.get("area_name") or ad.get("district") or "")

        if max_rooms and rooms is not None and rooms > max_rooms:
            _record_reject(listing_id, rent, area, rooms, "rooms_above_max")
            continue
        if min_rooms and rooms is not None and rooms < min_rooms:
            _record_reject(listing_id, rent, area, rooms, "rooms_below_min")
            continue
        after_rooms += 1

        if min_area is not None and area is not None and area < min_area:
            _record_reject(listing_id, rent, area, rooms, "area_below_min")
            continue
        if max_area is not None and area is not None and area > max_area:
            _record_reject(listing_id, rent, area, rooms, "area_above_max")
            continue
        if min_rent is not None and rent is not None and rent < min_rent:
            _record_reject(listing_id, rent, area, rooms, "rent_below_min")
            continue
        if max_rent is not None and rent is not None and rent > max_rent:
            _record_reject(listing_id, rent, area, rooms, "rent_above_max")
            continue
        if max_rent is not None and rent is not None and rent <= max_rent:
            under_8500 += 1
        after_max_rent += 1

        if require_known_area and area is None:
            _record_reject(listing_id, rent, area, rooms, "area_missing_required")
            continue
        after_sqm += 1
        after_area += 1

        location_text = " ".join(
            filter(
                None,
                [
                    city,
                    _text_value(ad.get("address")),
                    _text_value(ad.get("location")),
                    normalize_text(ad.get("title") or ""),
                ],
            )
        )

        if municipality:
            if municipality in zone_a_municipalities:
                zone_a_matched += 1
            elif municipality in zone_b_excluded:
                _record_reject(listing_id, rent, area, rooms, "location_not_accepted")
                continue
            elif municipality in zone_a_overlap_places:
                zone_a_matched += 1
            else:
                _record_reject(listing_id, rent, area, rooms, "location_not_accepted")
                continue
        else:
            if _contains_any(location_text, zone_b_excluded):
                _record_reject(listing_id, rent, area, rooms, "location_not_accepted")
                continue
            if _contains_any(location_text, zone_a_municipalities) or _contains_any(location_text, zone_a_overlap_places):
                zone_a_matched += 1
            else:
                location_unknown += 1
                _record_reject(listing_id, rent, area, rooms, "location_unknown")
                continue
        if _has_keyword(neighborhood, exclude_neighborhood):
            _record_reject(listing_id, rent, area, rooms, "neighborhood_excluded")
            continue

        text = " ".join(
            filter(
                None,
                [
                    normalize_text(ad.get("title")),
                    normalize_text(ad.get("description")),
                    normalize_text(ad.get("text")),
                    normalize_text(ad.get("address")),
                    neighborhood,
                ],
            )
        )
        if include_keywords and not _has_keyword(text, include_keywords):
            _record_reject(listing_id, rent, area, rooms, "include_keywords_missing")
            continue

        score, matched_rules, rejected_rules = _detect_text_features(text, POSITIVE_FEATURE_PATTERNS, NEGATIVE_FEATURE_PATTERNS)
        if target_rooms is not None and rooms is not None:
            score += max(0.0, 2.0 - abs(rooms - target_rooms))
        if target_area is not None and area is not None:
            score += max(0.0, 4.0 - abs(area - target_area) * 0.05)

        rent_per_sqm = None
        if rent is not None and area is not None and area > 0:
            rent_per_sqm = rent / area
            if max_rent_per_sqm is not None and rent_per_sqm > max_rent_per_sqm:
                score -= max(0.0, rent_per_sqm - max_rent_per_sqm)

        needs_review_reasons: List[str] = []
        if score < 0:
            needs_review_reasons.append("low_score")

        candidate = {
            "id": listing_id,
            "item": ad,
            "title": normalize_text(ad.get("title")),
            "url": ad.get("url") or "",
            "municipality": municipality or city,
            "city": ad.get("city") or "",
            "address": get_address(ad),
            "area_name": get_area_name(ad),
            "area": area,
            "rent": rent,
            "rooms": rooms,
            "district": neighborhood,
            "score": score,
            "selection_method": "scored",
            "matched_rules": matched_rules,
            "rejected_rules": rejected_rules,
            "needs_review_reasons": needs_review_reasons,
            "publication_ts": get_most_recent_publication_ts(ad),
            "rent_per_sqm": rent_per_sqm,
            "review_after_apply": bool(needs_review_reasons),
            "review_after_apply_reasons": needs_review_reasons,
        }

        candidates.append(candidate)

    candidates.sort(key=lambda x: (x.get("score", 0.0), x.get("publication_ts") or 0), reverse=True)
    if diagnostic:
        print("[INFO] Diagnostic counters:")
        print(f"  raw_listings_fetched={len(raw_candidates)}")
        print(f"  after_dedupe_seen={after_dedupe_seen}")
        print(f"  after_area={after_area}")
        print(f"  after_max_rent={after_max_rent}")
        print(f"  under_8500={under_8500}")
        print(f"  zone_a_matched={zone_a_matched}")
        print(f"  location_unknown={location_unknown}")
        print(f"  final_candidates={len(candidates)}")
        print("[INFO] First 10 rejected (id, rent, area, sqm, rooms, reason):")
        if not rejected_samples:
            print("  - no rejected listings captured")
        else:
            for item in rejected_samples:
                print(
                    "  - {id} | rent={rent} area={area} sqm={sqm} rooms={rooms} reason={reason}".format(
                        id=item["id"],
                        rent=item["rent"],
                        area=item["area"],
                        sqm=item["sqm"],
                        rooms=item["rooms"],
                        reason=item["reason"],
                    )
                )
        print("[INFO] First 5 candidates (id, municipality, city, address, rent, sqm, url):")
        for row in candidates[:5]:
            print(
                "  - {id} | {municipality} | {city} | {address} | {rent} | {sqm} | {url}".format(
                    id=row["id"],
                    municipality=row.get("municipality") or "-",
                    city=row.get("city") or "-",
                    address=row.get("address") or "-",
                    rent=row.get("rent"),
                    sqm=row.get("area"),
                    url=row.get("url"),
                )
            )

    top_candidates = candidates[:top_n]
    if top_candidates:
        print_candidates_table(top_candidates)
    return candidates, top_candidates


def main() -> int:
    p = argparse.ArgumentParser(description="HomeQ daily notifier")
    p.add_argument("--config", default="C:/tmp/homeq_runner_config.json")
    p.add_argument("--state-dir", default="C:/tmp/homeq_runner_state")
    p.add_argument("--top", type=int, default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--live-run", action="store_true")
    p.add_argument("--auth-check", action="store_true", help="verify browser token only")
    args = p.parse_args()
    if args.auth_check and args.live_run:
        print("[ERROR] --auth-check and --live-run are mutually exclusive.")
        return 2
    if args.dry_run and args.live_run:
        print("[ERROR] --dry-run and --live-run are mutually exclusive.")
        return 2

    cfg = load_json(Path(args.config), {})
    if not cfg:
        print("Config not found:", args.config)
        return 1

    state_dir = Path(args.state_dir)
    state = read_state(state_dir)
    if not isinstance(state.get("seen"), list):
        state["seen"] = []
    seen = _load_applied_ids(state_dir)

    active_left = int(cfg.get("max_active_applications", 5)) - int(state.get("active_applications", 0))
    if active_left < 0:
        active_left = 0
    token = load_token(state_dir, cfg)

    
    if args.auth_check:
        if not token:
            print("AUTH_RELOGIN_REQUIRED")
            print("auth_ready no")
            print("verify status AUTH_RELOGIN_REQUIRED")
            return 5
        _, device_id = _load_browser_storage_token(cfg)
        status = _verify_token(token, device_id)
        print(f"auth_ready {'yes' if status == 200 else 'no'}")
        print(f"verify status {status}")
        if status != 200:
            print(AUTH_RELOGIN_REQUIRED)
            return 5
        return 0

    if not token:
        print("[ERROR] No auth token available. Update browser localStorage token source.")
        print(AUTH_RELOGIN_REQUIRED)
        return 5

    _, device_id = _load_browser_storage_token(cfg)
    verify_status = _verify_token(token, device_id)
    if verify_status != 200:
        print(f"[ERROR] Token verify failed with status {verify_status}")
        print(AUTH_RELOGIN_REQUIRED)
        return 5


    top_n = int(cfg.get("output", {}).get("top_n", 5))
    if args.top is not None:
        top_n = args.top
    top_n = max(1, min(int(top_n), 5))

    candidates, top_candidates = main_v2(cfg, token, top_n=top_n, seen=seen, diagnostic=args.dry_run)

    delay = float(cfg.get("application_delay_seconds", 1.5))
    sent = 0
    applied = []

    for idx, row in enumerate(top_candidates):
        if active_left <= 0:
            break

        payload = build_payload(row["item"], cfg, idx)
        result: Dict[str, Any] = {
            "ok": False,
            "status": "SKIPPED_DRY_RUN",
            "status_code": None,
            "endpoint": None,
            "response": None,
        }

        if not args.dry_run:
            result = apply_to_homeq(payload, token)
            append_log(
                state_dir,
                {
                    "ts": utcnow(),
                    "id": row["id"],
                    "title": row.get("title"),
                    "address": row.get("address"),
                    "dry_run": not args.live_run,
                    "score": row.get("score"),
                    "selection_method": row.get("selection_method"),
                    "matched_rules": row.get("matched_rules", []),
                    "rejected_rules": row.get("rejected_rules", []),
                    "review_after_apply": bool(row.get("review_after_apply", False)),
                    "review_after_apply_reasons": row.get("review_after_apply_reasons", []),
                    "listing_id": row.get("id"),
                    "url": row.get("url"),
                    "rent": row.get("rent"),
                    "sqm": row.get("area"),
                    "rooms": row.get("rooms"),
                    "area": row.get("district"),
                    "score_reasons": list(row.get("matched_rules", [])) + list(row.get("rejected_rules", [])) + list(row.get("needs_review_reasons", [])),
                    "payload": payload,
                    "result": result,
                },
            )

        if not args.dry_run and result["ok"]:
            seen.add(row["id"])
            applied.append(row["id"])
            sent += 1
            active_left -= 1

        if not args.dry_run and result["ok"] and delay > 0 and idx < len(top_candidates) - 1 and active_left > 0:
            time.sleep(delay)

    if not args.dry_run:
        state["seen"] = list(dict.fromkeys(list(seen) + applied))
        state["active_applications"] = int(state.get("active_applications", 0)) + sent
        state["last_run"] = utcnow()
        write_state(state_dir, state)

    print(f"[INFO] Completed. Candidates: {len(candidates)} | Applied: {sent} | Active left: {active_left}")
    return 0 if sent else 1












if __name__ == "__main__":
    raise SystemExit(main())



















































