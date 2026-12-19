"""台股全市場集保大戶持股抓取與三層產業分類彙總腳本。

資料來源：
- 集保開放資料（股權分散表 CSV）：TDCC Open Data id=1-5
- 第 1 層官方產業：TWSE t187ap03_L（上市）、TPEx mopsfin_t187ap03_O（上櫃）、選配 mopsfin_t187ap03_R（興櫃）
- 第 2 層官方價值鏈：data/value_chains.json（選配，自行以獨立腳本建立或維護）
- 第 3 層自訂研究細分：優先讀取環境變數 CUSTOM_TAXONOMY_CSV_URL（Google Sheet CSV），
  若未設定或讀取失敗，改讀本地 data/custom_taxonomy.csv
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

# 官方端點設定
TDCC_URLS = [
    "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5",
    "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5",
]
TWSE_PROFILE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_PROFILE_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
EMERGING_PROFILE_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R"

TWSE_QUOTE_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX_QUOTE_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"

# 環境變數設定
INCLUDE_EMERGING = os.getenv("INCLUDE_EMERGING", "false").lower() == "true"
CUSTOM_TAXONOMY_CSV_URL = os.getenv("CUSTOM_TAXONOMY_CSV_URL", "").strip()
HISTORY_WEEKS = int(os.getenv("HISTORY_WEEKS", "12"))
ALLOW_INSECURE_SSL = os.getenv("ALLOW_INSECURE_SSL", "false").lower() == "true"

BASE_DIR = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = BASE_DIR / "data" / "snapshots"
VALUE_CHAIN_FILE = BASE_DIR / "data" / "value_chains.json"
SUBSECTOR_DICT_FILE = BASE_DIR / "data" / "industry_subsectors.json"
LOCAL_TAXONOMY_FILE = BASE_DIR / "data" / "custom_taxonomy.csv"
OUTPUT_FILE = BASE_DIR / "public" / "data" / "latest.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TW-TDCC-Screener/1.1)",
    "Accept": "*/*",
}

# TWSE / TPEx 官方產業別代碼對照表
INDUSTRY_MAP = {
    "01": "水泥工業",
    "02": "食品工業",
    "03": "塑膠工業",
    "04": "紡織纖維",
    "05": "電機機械",
    "06": "電器電纜",
    "08": "玻璃陶瓷",
    "09": "造紙工業",
    "10": "鋼鐵工業",
    "11": "橡膠工業",
    "12": "汽車工業",
    "13": "電子工業",
    "14": "建材營造業",
    "15": "航運業",
    "16": "觀光餐旅",
    "17": "金融保險業",
    "18": "貿易百貨業",
    "19": "綜合",
    "20": "其他業",
    "21": "化學工業",
    "22": "生技醫療業",
    "23": "油電燃氣業",
    "24": "半導體業",
    "25": "電腦及週邊設備業",
    "26": "光電業",
    "27": "通信網路業",
    "28": "電子零組件業",
    "29": "電子通路業",
    "30": "資訊服務業",
    "31": "其他電子業",
    "32": "文化創意業",
    "33": "農業科技業",
    "35": "綠能環保",
    "36": "數位雲端",
    "37": "運動休閒",
    "38": "居家生活",
    "80": "管理股票",
    "91": "存託憑證",
}


def http_get_text(url: str, timeout: int = 45, retries: int = 3) -> str:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout, verify=True)
            resp.raise_for_status()
            # 台灣政府 Open Data 常見 UTF-8 / Big5
            raw = resp.content
            for enc in ("utf-8-sig", "utf-8", "cp950"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", errors="replace")
        except requests.exceptions.SSLError as e:
            last_err = e
            if ALLOW_INSECURE_SSL:
                print(f"[WARN] SSL 驗證失敗，依 ALLOW_INSECURE_SSL 改用未驗證連線：{url}")
                resp = requests.get(url, headers=HEADERS, timeout=timeout, verify=False)
                resp.raise_for_status()
                return resp.content.decode("utf-8-sig", errors="replace")
            print(f"[WARN] 第 {attempt} 次 SSL 錯誤 ({url}): {e}")
        except Exception as e:
            last_err = e
            print(f"[WARN] 第 {attempt} 次連線失敗 ({url}): {e}")
    raise RuntimeError(f"GET failed for {url}: {last_err}")


def http_get_json(url: str, timeout: int = 45) -> Any:
    return json.loads(http_get_text(url, timeout=timeout))


def to_int(val: Any) -> int:
    s = str(val or "").replace(",", "").strip()
    if not s or s in ("--", "---", "N/A", "-"):
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def to_float(val: Any) -> float | None:
    s = str(val or "").replace(",", "").replace("%", "").strip()
    if not s or s in ("--", "---", "N/A", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def calc_vol_change_pct(curr_vol: float | None, prev_vol: float | None) -> float | None:
    """計算本週量能相較上週快照之增減百分比（無基準或前週為 0 則回傳 None）。"""
    if curr_vol is None or prev_vol is None or prev_vol <= 0:
        return None
    return round((curr_vol - prev_vol) / prev_vol * 100, 1)


def norm_label(val: str) -> str:
    return re.sub(r"\s+", " ", (val or "").replace("\u3000", " ").strip())


def normalize_industry(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return "未分類"
    if s.isdigit():
        code = s.zfill(2)
        return INDUSTRY_MAP.get(code, f"其他({code})")
    return s


def fetch_stock_master() -> dict[str, dict[str, Any]]:
    """第 1 層：抓取全市場上市、上櫃（及選配興櫃）公司基本資料。"""
    master: dict[str, dict[str, Any]] = {}

    for row in http_get_json(TWSE_PROFILE_URL):
        code = str(row.get("公司代號", "")).strip()
        if not code:
            continue
        master[code] = {
            "code": code,
            "name": str(row.get("公司簡稱") or row.get("公司名稱") or code).strip(),
            "market": "上市",
            "industry": normalize_industry(row.get("產業別")),
        }

    for row in http_get_json(TPEX_PROFILE_URL):
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        if not code:
            continue
        master[code] = {
            "code": code,
            "name": str(row.get("CompanyAbbreviation") or row.get("CompanyName") or code).strip(),
            "market": "上櫃",
            "industry": normalize_industry(row.get("SecuritiesIndustryCode")),
        }

    if INCLUDE_EMERGING:
        try:
            for row in http_get_json(EMERGING_PROFILE_URL):
                code = str(row.get("SecuritiesCompanyCode") or row.get("公司代號") or "").strip()
                if not code or code in master:
                    continue
                master[code] = {
                    "code": code,
                    "name": str(
                        row.get("CompanyAbbreviation")
                        or row.get("公司簡稱")
                        or row.get("CompanyName")
                        or code
                    ).strip(),
                    "market": "興櫃",
                    "industry": normalize_industry(
                        row.get("SecuritiesIndustryCode") or row.get("產業別")
                    ),
                }
        except Exception as e:
            print(f"[WARN] 興櫃清單抓取失敗，略過：{e}")

    print(f"[INFO] 標的母體家數：{len(master)}（INCLUDE_EMERGING={INCLUDE_EMERGING}）")
    return master


def fetch_latest_quotes() -> dict[str, dict[str, Any]]:
    """抓取最新一個交易日的收盤價與成交張數（股數 / 1000）。"""
    quotes: dict[str, dict[str, Any]] = {}

    try:
        for row in http_get_json(TWSE_QUOTE_URL):
            code = str(row.get("Code", "")).strip()
            if not code:
                continue
            quotes[code] = {
                "close": to_float(row.get("ClosingPrice")),
                "vol_lots": round(to_int(row.get("TradeVolume")) / 1000, 1),
            }
    except Exception as e:
        print(f"[WARN] 上市行情抓取失敗：{e}")

    try:
        for row in http_get_json(TPEX_QUOTE_URL):
            code = str(row.get("SecuritiesCompanyCode", "")).strip()
            if not code:
                continue
            quotes[code] = {
                "close": to_float(row.get("Close")),
                "vol_lots": round(to_int(row.get("TradingShares")) / 1000, 1),
            }
    except Exception as e:
        print(f"[WARN] 上櫃行情抓取失敗：{e}")

    print(f"[INFO] 行情筆數：{len(quotes)}")
    return quotes


def fetch_tdcc_snapshot(valid_codes: set[str]) -> tuple[str, dict[str, dict[str, Any]]]:
    """抓取最新一週集保股權分散表並彙總 400 / 600 / 800 / 1000 張與總人數。"""
    csv_text: str | None = None
    last_err: Exception | None = None
    for url in TDCC_URLS:
        try:
            text = http_get_text(url, timeout=60)
            if "持股分級" in text:
                csv_text = text
                print(f"[INFO] 成功取得集保 CSV：{url}")
                break
        except Exception as e:
            last_err = e
    if not csv_text:
        raise RuntimeError(f"無法取得有效集保 CSV：{last_err}")

    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    data_date = ""
    agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "pct_400": 0.0,
            "pct_600": 0.0,
            "pct_800": 0.0,
            "pct_1000": 0.0,
            "holders": 0,
            "total_shares": 0,
            "_sum_holders_1_15": 0,
            "_sum_shares_1_15": 0,
        }
    )

    for raw_row in reader:
        row = {k.strip(): (v or "").strip() for k, v in raw_row.items() if k}
        code = row.get("證券代號", "").strip()
        if not code or code.startswith("Y") or code not in valid_codes:
            continue

        row_date = row.get("資料日期", "")
        if row_date and not data_date:
            data_date = row_date

        level = to_int(row.get("持股分級"))
        holders = to_int(row.get("人數"))
        shares = to_int(row.get("股數"))
        pct = (
            to_float(row.get("占集保庫存數比例%"))
            or to_float(row.get("佔集保庫存數比例%"))
            or to_float(row.get("占集保庫存數比例"))
            or to_float(row.get("佔集保庫存數比例"))
            or 0.0
        )

        rec = agg[code]
        if 1 <= level <= 15:
            rec["_sum_holders_1_15"] += holders
            rec["_sum_shares_1_15"] += shares
        if 12 <= level <= 15:
            rec["pct_400"] += pct
        if 13 <= level <= 15:
            rec["pct_600"] += pct
        if 14 <= level <= 15:
            rec["pct_800"] += pct
        if level == 15:
            rec["pct_1000"] += pct
        elif level == 17:
            rec["holders"] = holders
            rec["total_shares"] = shares

    cleaned: dict[str, dict[str, Any]] = {}
    for code, rec in agg.items():
        holders = rec["holders"] or rec["_sum_holders_1_15"]
        total_shares = rec["total_shares"] or rec["_sum_shares_1_15"]
        cleaned[code] = {
            "pct_400": round(rec["pct_400"], 2),
            "pct_600": round(rec["pct_600"], 2),
            "pct_800": round(rec["pct_800"], 2),
            "pct_1000": round(rec["pct_1000"], 2),
            "holders": holders,
            "total_shares": total_shares,
        }

    if not re.fullmatch(r"\d{8}", data_date):
        data_date = datetime.now(timezone.utc).strftime("%Y%m%d")

    print(f"[INFO] 集保資料日期：{data_date}，匹配股票數：{len(cleaned)}")
    return data_date, cleaned


def load_value_chains() -> dict[str, list[dict[str, str]]]:
    """第 2 層：讀取本地產業價值鏈 JSON。"""
    if not VALUE_CHAIN_FILE.exists():
        return {}
    try:
        data = json.loads(VALUE_CHAIN_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        print(f"[WARN] value_chains.json 讀取失敗：{e}")
        return {}


def load_industry_dictionary() -> tuple[dict[str, Any], dict[str, str]]:
    """讀取全部 38 個官方產業與 9 大跨產業研究主題之細分字典。"""
    if not SUBSECTOR_DICT_FILE.exists():
        return {"officialIndustries": [], "crossThemes": []}, {}
    try:
        data = json.loads(SUBSECTOR_DICT_FILE.read_text(encoding="utf-8"))
        macro_map = {
            str(item.get("industry", "")).strip(): str(item.get("macro", "未分類")).strip()
            for item in data.get("officialIndustries", [])
            if item.get("industry")
        }
        print(
            f"[INFO] 已載入全產業細分字典：{len(data.get('officialIndustries', []))} 官方產業 / "
            f"{len(data.get('crossThemes', []))} 跨產業主題"
        )
        return data, macro_map
    except Exception as e:
        print(f"[WARN] industry_subsectors.json 讀取失敗：{e}")
        return {"officialIndustries": [], "crossThemes": []}, {}


def parse_taxonomy_csv(text: str) -> dict[str, list[dict[str, str]]]:
    """解析 4 欄或 6 欄的自訂族群 CSV。"""
    tags: dict[str, list[dict[str, str]]] = defaultdict(list)
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    for raw_row in reader:
        row = {k.strip().lower(): (v or "").strip() for k, v in raw_row.items() if k}
        code = row.get("code", "").strip()
        group = norm_label(row.get("group", ""))
        if not code or code.startswith("#") or not group:
            continue
        tags[code].append(
            {
                "group": group,
                "sub": norm_label(row.get("sub", "")) or "未細分",
                "detail": norm_label(row.get("detail", "")),
                "role": norm_label(row.get("role", "")) or "核心",
                "note": row.get("note", "").strip(),
            }
        )
    return tags


def load_custom_taxonomy() -> tuple[str, dict[str, list[dict[str, str]]]]:
    """第 3 層：優先讀 Google Sheet CSV URL，失敗或未設時退回本地 CSV。"""
    if CUSTOM_TAXONOMY_CSV_URL:
        try:
            text = http_get_text(CUSTOM_TAXONOMY_CSV_URL, timeout=30)
            tags = parse_taxonomy_csv(text)
            if tags:
                print(f"[INFO] 已從 Google Sheet CSV 載入 {sum(len(v) for v in tags.values())} 筆自訂標籤")
                return "google_sheet", tags
            print("[WARN] Google Sheet CSV 無有效資料，改查本地範本")
        except Exception as e:
            print(f"[WARN] Google Sheet CSV 讀取失敗，改查本地範本：{e}")

    if LOCAL_TAXONOMY_FILE.exists():
        text = LOCAL_TAXONOMY_FILE.read_text(encoding="utf-8-sig")
        tags = parse_taxonomy_csv(text)
        print(f"[INFO] 已從本地 data/custom_taxonomy.csv 載入 {sum(len(v) for v in tags.values())} 筆自訂標籤")
        return "local_csv", tags

    return "none", {}


def save_snapshot(data_date: str, snapshot: dict[str, dict[str, Any]]) -> None:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SNAPSHOT_DIR / f"{data_date}.json"
    path.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def load_recent_snapshots(limit: int) -> list[tuple[str, dict[str, dict[str, Any]]]]:
    if not SNAPSHOT_DIR.exists():
        return []
    files = sorted(p for p in SNAPSHOT_DIR.glob("*.json") if re.fullmatch(r"\d{8}", p.stem))[-limit:]
    out = []
    for p in files:
        out.append((p.stem, json.loads(p.read_text(encoding="utf-8"))))
    return out


def main() -> None:
    master = fetch_stock_master()
    quotes = fetch_latest_quotes()
    data_date, current_tdcc = fetch_tdcc_snapshot(set(master.keys()))

    # 將最新成交張數一併存入當週快照，供下週計算量能增減 %
    for code, rec in current_tdcc.items():
        q = quotes.get(code)
        if q and q.get("vol_lots") is not None:
            rec["vol_lots"] = q["vol_lots"]

    save_snapshot(data_date, current_tdcc)
    recent = load_recent_snapshots(HISTORY_WEEKS)
    dates = [d for d, _ in recent]
    prev_data = recent[-2][1] if len(recent) >= 2 else {}

    value_chains = load_value_chains()
    industry_dict, macro_map = load_industry_dictionary()
    taxonomy_source, custom_tags = load_custom_taxonomy()

    stocks_out = []
    macro_set: set[str] = set()
    industry_set: set[str] = set()
    chain_set: set[str] = set()
    custom_group_set: set[str] = set()

    for code in sorted(current_tdcc.keys()):
        info = master[code]
        curr = current_tdcc[code]
        prev = prev_data.get(code)
        q = quotes.get(code, {})
        industry_set.add(info["industry"])
        macro_label = macro_map.get(info["industry"], "其他未分類")
        macro_set.add(macro_label)

        chains = value_chains.get(code, [])
        for c in chains:
            if isinstance(c, dict) and c.get("chain"):
                chain_set.add(str(c["chain"]))

        c_tags = custom_tags.get(code, [])
        for t in c_tags:
            custom_group_set.add(t["group"])

        curr_vol = curr.get("vol_lots") if curr.get("vol_lots") is not None else q.get("vol_lots")

        if prev:
            d_400 = round(curr["pct_400"] - prev["pct_400"], 2)
            d_600 = round(curr["pct_600"] - prev["pct_600"], 2)
            d_800 = round(curr["pct_800"] - prev["pct_800"], 2)
            d_1000 = round(curr["pct_1000"] - prev["pct_1000"], 2)
            d_holders = curr["holders"] - prev["holders"]
            d_holders_pct = (
                round(d_holders / prev["holders"] * 100, 2) if prev["holders"] > 0 else None
            )
            share_chg_pct = (
                round((curr["total_shares"] - prev["total_shares"]) / prev["total_shares"] * 100, 2)
                if prev["total_shares"] > 0
                else 0.0
            )
            corp_action = abs(share_chg_pct) >= 2.0
            vol_change_pct = calc_vol_change_pct(curr_vol, prev.get("vol_lots"))
        else:
            d_400 = d_600 = d_800 = d_1000 = None
            d_holders = d_holders_pct = None
            share_chg_pct = 0.0
            corp_action = False
            vol_change_pct = None

        # [日期, 1000張%, 800張%, 600張%, 400張%, 總人數]
        history = []
        for d_str, snap in recent:
            item = snap.get(code)
            if item:
                history.append(
                    [d_str, item["pct_1000"], item["pct_800"], item["pct_600"], item["pct_400"], item["holders"]]
                )

        stocks_out.append(
            {
                "code": code,
                "name": info["name"],
                "market": info["market"],
                "macro": macro_label,
                "industry": info["industry"],
                "chains": chains,
                "customTags": c_tags,
                "close": q.get("close"),
                "volLots": curr_vol,
                "vol_change_pct": vol_change_pct,
                "pct400": curr["pct_400"],
                "pct600": curr["pct_600"],
                "pct800": curr["pct_800"],
                "pct1000": curr["pct_1000"],
                "holders": curr["holders"],
                "dPct400": d_400,
                "dPct600": d_600,
                "dPct800": d_800,
                "dPct1000": d_1000,
                "dHolders": d_holders,
                "dHoldersPct": d_holders_pct,
                "shareChgPct": share_chg_pct,
                "corpActionFlag": corp_action,
                "history": history,
            }
        )

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": {
            "dataDate": data_date,
            "prevDate": dates[-2] if len(dates) >= 2 else None,
            "dates": dates,
            "stockCount": len(stocks_out),
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "hasWeeklyDiff": len(recent) >= 2,
            "taxonomySource": taxonomy_source,
            "includeEmerging": INCLUDE_EMERGING,
            "isPlaceholder": False,
            "version": "2.0",
        },
        "macros": sorted(macro_set),
        "industries": sorted(industry_set),
        "valueChains": sorted(chain_set),
        "customGroups": sorted(custom_group_set),
        "industryDictionary": industry_dict,
        "stocks": stocks_out,
    }
    OUTPUT_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    print(
        f"[DONE] 已輸出 {OUTPUT_FILE}｜{len(stocks_out)} 檔｜"
        f"{len(industry_set)} 個官方產業｜{len(custom_group_set)} 個自訂大族群"
    )


if __name__ == "__main__":
    main()
