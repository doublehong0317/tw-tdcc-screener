"""建立第 2 層官方產業價值鏈對照檔（data/value_chains.json）。

資料來源：櫃買中心／證交所「產業價值鏈資訊平台」（https://ic.tpex.org.tw/）
輸出格式（供 scripts/fetch_tdcc.py 直接讀取）：
{
  "2330": [
    {"chain": "半導體", "tier": "中游"}
  ]
}

注意：若網站改版導致抓取結果為 0 筆，腳本會保留原本的 data/value_chains.json
並印出診斷資訊，不會覆寫成空檔。
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests

BASE_URL = "https://ic.tpex.org.tw/"
BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_FILE = BASE_DIR / "data" / "value_chains.json"
SLEEP_SEC = float(os.getenv("VC_SLEEP_SEC", "1.0"))
ALLOW_INSECURE_SSL = os.getenv("ALLOW_INSECURE_SSL", "false").lower() == "true"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TW-TDCC-Screener/1.1)",
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5",
}

TIER_KEYWORDS = ("上游", "中游", "下游")
STOCK_PARAM_NAMES = ("stk_code", "code", "stock_code", "stock")


def clean_text(s: str) -> str:
    s = html.unescape(s or "")
    s = re.sub(r"\s+", " ", s.replace("\u3000", " ")).strip()
    return s


def http_get_text(url: str, timeout: int = 30, retries: int = 3) -> str:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout, verify=True)
            resp.raise_for_status()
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
        time.sleep(1.5 * attempt)
    raise RuntimeError(f"GET failed for {url}: {last_err}")


class ChainIndexParser(HTMLParser):
    """從首頁擷取所有產業鏈頁面連結（含 ic= 查詢參數）。"""

    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.chains: dict[str, tuple[str, str]] = {}
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        href = attr_map.get("href", "").strip()
        if not href or "ic=" not in href:
            return
        full_url = urljoin(self.base_url, href)
        qs = parse_qs(urlparse(full_url).query)
        ic_vals = qs.get("ic", [])
        if not ic_vals:
            return
        ic_code = ic_vals[0].strip()
        if not ic_code:
            return
        self._href = full_url
        self._buf = []
        self._cur_ic = ic_code

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            name = clean_text("".join(self._buf))
            if name and len(name) >= 2:
                prev = self.chains.get(self._cur_ic)
                if prev is None or len(name) > len(prev[0]):
                    self.chains[self._cur_ic] = (name, self._href)
            self._href = None
            self._buf = []


class ChainPageParser(HTMLParser):
    """從單一產業鏈頁面解析 上游／中游／下游 段落與對應股票代號。"""

    def __init__(self) -> None:
        super().__init__()
        self.current_tier = "未分層"
        self.records: list[tuple[str, str]] = []
        self._in_heading = False
        self._heading_buf: list[str] = []
        self._in_a = False
        self._a_href = ""
        self._a_buf: list[str] = []
        self._skip_depth = 0
        self.sample_links: list[str] = []

    def _detect_tier(self, text: str) -> str | None:
        t = clean_text(text)
        if len(t) > 12:
            return None
        for kw in TIER_KEYWORDS:
            if t == kw or t.startswith(kw):
                return kw
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tl = tag.lower()
        if tl in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if tl in ("h1", "h2", "h3", "h4", "h5", "th", "td", "div", "span", "strong", "b", "li", "p"):
            self._in_heading = True
            self._heading_buf = []

        if tl == "a":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            self._in_a = True
            self._a_href = attr_map.get("href", "").strip()
            self._a_buf = []
            if len(self.sample_links) < 15 and self._a_href:
                self.sample_links.append(self._a_href)

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_heading:
            self._heading_buf.append(data)
        if self._in_a:
            self._a_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        tl = tag.lower()
        if tl in ("script", "style") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return

        if tl == "a" and self._in_a:
            code = self._extract_stock_code(self._a_href, "".join(self._a_buf))
            if code:
                self.records.append((code, self.current_tier))
            self._in_a = False
            self._a_href = ""
            self._a_buf = []

        if self._in_heading and tl in ("h1", "h2", "h3", "h4", "h5", "th", "td", "div", "span", "strong", "b", "li", "p"):
            detected = self._detect_tier("".join(self._heading_buf))
            if detected:
                self.current_tier = detected
            self._in_heading = False
            self._heading_buf = []

    def _extract_stock_code(self, href: str, text: str) -> str | None:
        if not href:
            return None
        parsed = urlparse(href)
        qs = parse_qs(parsed.query)
        for p in STOCK_PARAM_NAMES:
            if p in qs:
                cand = qs[p][0].strip().upper()
                if re.fullmatch(r"\d{4,6}[A-Z]?", cand):
                    return cand
        if any(k in href.lower() for k in ("company", "stk", "stock")):
            m = re.match(r"^\s*(\d{4,6}[A-Z]?)\b", clean_text(text))
            if m:
                return m.group(1)
        return None


def discover_chains(index_html: str) -> dict[str, tuple[str, str]]:
    parser = ChainIndexParser(BASE_URL)
    parser.feed(index_html)
    return dict(sorted(parser.chains.items()))


def parse_chain_page(page_html: str) -> tuple[list[tuple[str, str]], list[str]]:
    parser = ChainPageParser()
    parser.feed(page_html)
    return parser.records, parser.sample_links


def merge_results(
    raw_by_chain: dict[str, list[tuple[str, str]]]
) -> dict[str, list[dict[str, str]]]:
    out: dict[str, dict[tuple[str, str], None]] = defaultdict(dict)
    for chain_name, pairs in raw_by_chain.items():
        for code, tier in pairs:
            out[code][(chain_name, tier)] = None
    return {
        code: [{"chain": ch, "tier": tr} for (ch, tr) in sorted(pair_map.keys())]
        for code, pair_map in sorted(out.items())
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="抓取產業價值鏈資訊平台建立 data/value_chains.json")
    ap.add_argument("--inspect", action="store_true", help="僅診斷首頁與單一頁面結構，不寫入檔案")
    ap.add_argument("--only", default="", help="僅抓取指定 ic 代碼（逗號分隔，例：5500,E000）")
    args = ap.parse_args()

    print(f"[INFO] 讀取首頁：{BASE_URL}")
    index_html = http_get_text(BASE_URL)
    chains = discover_chains(index_html)
    print(f"[INFO] 首頁偵測到 {len(chains)} 條產業鏈連結")

    if not chains:
        print("[ERROR] 未在首頁偵測到 ic= 產業鏈連結；可能網站改版或改用前端動態載入。")
        print("[DIAG] 首頁前 600 字元：")
        print(clean_text(index_html)[:600])
        return 2

    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        chains = {k: v for k, v in chains.items() if k in wanted}
        print(f"[INFO] 依 --only 篩選後剩 {len(chains)} 條")

    if args.inspect:
        preview = list(chains.items())[:10]
        print("[DIAG] 產業鏈清單前 10 筆：", preview)
        first_ic, (first_name, first_url) = next(iter(chains.items()))
        sample_html = http_get_text(first_url)
        recs, links = parse_chain_page(sample_html)
        print(f"[DIAG] 試抓 {first_ic} {first_name} ({first_url}) → 解析到 {len(recs)} 筆")
        print("[DIAG] 範例連結：", links[:10])
        print("[DIAG] 範例結果前 8 筆：", recs[:8])
        return 0

    raw_by_chain: dict[str, list[tuple[str, str]]] = {}
    for idx, (ic_code, (chain_name, url)) in enumerate(chains.items(), start=1):
        try:
            page_html = http_get_text(url)
            recs, sample_links = parse_chain_page(page_html)
            raw_by_chain[chain_name] = recs
            print(f"[{idx}/{len(chains)}] {ic_code} {chain_name}: {len(recs)} 筆")
            if idx == 1 and not recs:
                print(f"[DIAG] 第 1 條無結果，範例連結：{sample_links[:10]}")
        except Exception as e:
            print(f"[WARN] {ic_code} {chain_name} 抓取失敗，略過：{e}")
        if idx < len(chains):
            time.sleep(SLEEP_SEC)

    result = merge_results(raw_by_chain)
    if not result:
        print("[ERROR] 總解析筆數為 0，保留原檔案不覆寫。請用 --inspect 模式檢查網頁結構。")
        return 2

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    total_links = sum(len(v) for v in result.values())
    print(f"[DONE] 已寫入 {OUTPUT_FILE}｜涵蓋 {len(result)} 檔股票、共 {total_links} 筆價值鏈關聯")
    return 0


if __name__ == "__main__":
    sys.exit(main())
