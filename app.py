import time
import re
from datetime import date, timedelta
from urllib.parse import urlencode
import calendar
import html as html_lib

import jpholiday

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Bump City スケジュール検索", layout="wide")
st.title("Bump City スケジュール検索")
st.write("バンプ HP のスケジュールページから任意の文字列を検索します。")

st.info(
    "文字化けする場合は、左の「文字コードを指定」で切り替えてください。"
)

with st.sidebar:
    st.header("取得設定")
    base_url = st.text_input("日別ページURL", value="http://tomo-kaz.com/calendar/schedule.cgi")
    fixed_params = st.text_input("固定パラメータ", value="form=2")

    # 検索モードの選択（AND / OR / 完全一致）
    search_mode = st.selectbox(
        "複数ワードの検索方法（スペース区切り）",
        ["AND検索（すべて含む）", "OR検索（いずれかを含む）", "完全一致（スペース含む文字列）"],
        index=0,
    )

    encoding_choice = st.selectbox(
        "文字コード",
        ["自動判定", "cp932", "shift_jis", "euc_jp", "utf-8", "iso-2022-jp"],
        index=0,
        help="検索結果が文字化けする場合は cp932 または shift_jis を試してください。",
    )
    timeout = st.number_input("タイムアウト（秒）", min_value=3, max_value=60, value=20)
    delay = st.number_input("ページ間の待ち時間（秒）", min_value=0.5, max_value=10.0, value=1.0, step=0.5)
    max_days = st.number_input("1回の検索で確認する最大日数", min_value=1, max_value=1000, value=120)

c1, c2 = st.columns(2)
with c1:
    start_date = st.date_input("開始日", value=date.today())
with c2:
    end_date = st.date_input("終了日", value=date.today())

query = st.text_input(
    "検索する文字列",
    value="",
    placeholder="イベント名、曲名の一部など",
)

with st.expander("🔍 検索のコツ・入力例を見る"):
    st.markdown("""
    サイドバーで選択した「検索方法」に合わせて、以下のように文字を入力してください。
- **AND検索（すべて含む）**：単語をスペースで区切って入力します。
  - *入力例:* `フュージョン セッション` （「フュージョン」と「セッション」の両方を含むページがヒット）
- **OR検索（いずれかを含む）**：単語をスペースで区切って入力します。
  - *入力例:* `Jazz Rock` （「Jazz」または「Rock」のどちらかを含むページがヒット）
- **完全一致（スペース含む文字列・フレーズ）**：サイドバーで「完全一致」を選び、スペースを含めた一続きの言葉を入力します。
  - *入力例:* `So What` や `Atsushi BD` （スペースを挟んだままの並びで検索）
    """)

case_sensitive = st.checkbox("英字の大文字・小文字を区別する", value=False)
show_page_text = st.checkbox("検索結果にページ本文も表示する", value=False)


def make_url(base, fixed, d):
    params = {}
    for piece in fixed.split("&"):
        piece = piece.strip()
        if not piece:
            continue
        if "=" in piece:
            k, v = piece.split("=", 1)
            params[k] = v
        else:
            params[piece] = ""
    params.update({"year": str(d.year), "mon": str(d.month), "day": str(d.day)})
    return base + ("&" if "?" in base else "?") + urlencode(params)


def decode_html(response, forced):
    if forced != "自動判定":
        return response.content.decode(forced, errors="replace"), forced

    raw = response.content
    head = raw[:8192].lower()
    declared = None
    m = re.search(br'<meta[^>]+charset\s*=\s*["\']?([a-z0-9._-]+)', head)
    if m:
        declared = m.group(1).decode("ascii", errors="ignore")

    candidates = ([declared] if declared else []) + [
        "cp932", "shift_jis", "euc_jp", "utf-8", "iso-2022-jp"
    ]
    seen = set()
    valid = []
    for enc in candidates:
        if not enc or enc.lower() in seen:
            continue
        seen.add(enc.lower())
        try:
            decoded = raw.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
        if not decoded or "\ufffd" in decoded:
            continue
        japanese = sum(1 for ch in decoded if "\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff")
        mojibake = sum(decoded.count(mark) for mark in ["Ã", "Â", "縺", "繧", "譁", "ï¿½"])
        valid.append((japanese - mojibake * 20, enc, decoded))
    if valid:
        valid.sort(key=lambda x: x[0], reverse=True)
        _, enc, decoded = valid[0]
        return decoded, enc
    return raw.decode("cp932", errors="replace"), "cp932 (置換あり)"


def extract_mixi_url(soup):
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if "mixi.at/" in href or "mixi.jp/view_event.pl" in href:
            return href
    return None


def extract_mixi_detail(html_or_text: str) -> str:
    soup = BeautifulSoup(html_or_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    for sel in [
        "div.eventDetail",
        "div#event_detail",
        "div.viewEventBody",
        "div.contentsBody",
    ]:
        el = soup.select_one(sel)
        if el:
            txt = "\n".join(s.strip() for s in el.get_text("\n").splitlines() if s.strip())
            if len(txt) > 50:
                return txt

    text = "\n".join(s.strip() for s in soup.get_text("\n").splitlines() if s.strip())
    m = re.search(
        r"(?:^|\n)詳細\s*\n(.*?)(?=\nコメント\s*[\(（]\d+|\Z)",
        text,
        flags=re.S,
    )
    if m and len(m.group(1).strip()) > 50:
        return m.group(1).strip()
    return text


def match_tokens(target_text, raw_q, token_list, mode, case_sens):
    haystack = target_text if case_sens else target_text.casefold()
    if mode == "完全一致（スペース含む文字列）" or len(token_list) <= 1:
        pos = haystack.find(raw_q)
        if pos >= 0:
            return True, pos, len(raw_q)
        return False, -1, len(query.strip())
    if mode == "AND検索（すべて含む）":
        if all(token in haystack for token in token_list):
            return True, haystack.find(token_list[0]), len(token_list[0])
        return False, -1, len(query.strip())
    if mode == "OR検索（いずれかを含む）":
        matched_tokens = [t for t in token_list if t in haystack]
        if matched_tokens:
            return True, haystack.find(matched_tokens[0]), len(matched_tokens[0])
        return False, -1, len(query.strip())
    return False, -1, len(query.strip())


def fetch(url, timeout_seconds, forced_encoding):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"
    }
    response = requests.get(url, headers=headers, timeout=timeout_seconds)
    response.raise_for_status()
    html, enc = decode_html(response, forced_encoding)
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    mixi_url = extract_mixi_url(soup)
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = "\n".join(s.strip() for s in soup.get_text("\n").splitlines() if s.strip())
    return text, title, enc, response.status_code, mixi_url


if st.button("検索開始", type="primary", use_container_width=True):
    if start_date > end_date:
        st.error("開始日は終了日以前にしてください。")
    elif not query.strip():
        st.error("検索する文字列を入力してください。")
    elif (end_date - start_date).days + 1 > max_days:
        st.error(f"検索期間が上限の{max_days}日を超えています。")
    elif not base_url.strip().startswith(("http://", "https://")):
        st.error("日別ページURLは http:// または https:// で始めてください。")
    else:
        days = (end_date - start_date).days + 1
        results, errors = [], []
        progress = st.progress(0, text="検索準備中…")
        current = st.empty()

        # 検索ワードの分解・準備（全角・半角スペースで分割）
        raw_query = query if case_sensitive else query.casefold()
        tokens = [t for t in re.split(r"[\s ]+", raw_query) if t]

        for i in range(days):
            d = start_date + timedelta(days=i)
            url = make_url(base_url.strip(), fixed_params.strip(), d)
            current.write(f"確認中：{d.isoformat()}（{i+1}/{days}日目） — 現在のヒット件数
