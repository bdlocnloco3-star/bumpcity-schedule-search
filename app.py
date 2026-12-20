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
            current.write(f"確認中：{d.isoformat()}（{i+1}/{days}日目） — 現在のヒット件数：{len(results)}件")
            try:
                text, title, encoding, status, mixi_url = fetch(url, timeout, encoding_choice)
                source_label = "スケジュール"
                detail_url = url

                is_matched, match_pos, match_length = match_tokens(
                    text, raw_query, tokens, search_mode, case_sensitive
                )

                if not is_matched and mixi_url:
                    try:
                        m_res = requests.get(
                            mixi_url,
                            headers={
                                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"
                            },
                            timeout=timeout,
                        )
                        m_res.raise_for_status()

                        # mixiはEUC-JPが基本のため、まずeuc_jpで厳密デコードを試す
                        if encoding_choice == "自動判定":
                            try:
                                m_html = m_res.content.decode("euc_jp", errors="strict")
                                m_enc = "euc_jp"
                            except UnicodeDecodeError:
                                m_html, m_enc = decode_html(m_res, "euc_jp")
                        else:
                            m_html, m_enc = decode_html(m_res, encoding_choice)

                        m_detail = extract_mixi_detail(m_html)
                        m_matched, m_pos, m_len = match_tokens(
                            m_detail, raw_query, tokens, search_mode, case_sensitive
                        )
                        target_for_result = m_detail

                        # 「詳細」切り出しで見つからなければ、ページ全体テキストでも再判定
                        if not m_matched:
                            m_soup = BeautifulSoup(m_html, "html.parser")
                            for tag in m_soup(["script", "style", "noscript"]):
                                tag.decompose()
                            m_full = "\n".join(
                                s.strip() for s in m_soup.get_text("\n").splitlines() if s.strip()
                            )
                            m_matched, m_pos, m_len = match_tokens(
                                m_full, raw_query, tokens, search_mode, case_sensitive
                            )
                            if m_matched:
                                target_for_result = m_full

                        if m_matched:
                            is_matched = True
                            match_pos = m_pos
                            match_length = m_len
                            text = target_for_result
                            encoding = m_enc
                            source_label = "mixi詳細"
                            detail_url = m_res.url or mixi_url
                    except Exception as e:
                        errors.append({
                            "日付": d.isoformat(),
                            "URL": mixi_url,
                            "エラー": f"mixi取得失敗: {type(e).__name__}: {e}",
                        })

                if is_matched:
                    left = max(0, match_pos - 120)
                    right = min(len(text), match_pos + match_length + 120)
                    snippet = text[left:right].replace("\n", " / ")
                    if left:
                        snippet = "…" + snippet
                    if right < len(text):
                        snippet += "…"
                    results.append({
                        "日付": d.isoformat(),
                        "検索元": source_label,
                        "ページタイトル": title,
                        "該当箇所": snippet,
                        "詳細ページ": detail_url,
                        "文字コード": encoding,
                        "本文": text,
                    })
            except requests.HTTPError as e:
                code = e.response.status_code if e.response is not None else "HTTP error"
                errors.append({"日付": d.isoformat(), "URL": url, "エラー": f"HTTP {code}: {e}"})
            except Exception as e:
                errors.append({"日付": d.isoformat(), "URL": url, "エラー": f"{type(e).__name__}: {e}"})
            progress.progress((i + 1) / days, text=f"{i+1}/{days}日確認済み（ヒット：{len(results)}件）")
            if i < days - 1:
                time.sleep(float(delay))

        progress.empty()
        current.empty()
        st.session_state["results_v2"] = results
        st.session_state["errors_v2"] = errors
        st.session_state["show_text_v2"] = show_page_text
        st.session_state["range_v2"] = f"{start_date.isoformat()} ～ {end_date.isoformat()}"
        st.session_state["query_v2"] = query.strip()

if "results_v2" in st.session_state:
    results = st.session_state["results_v2"]
    errors = st.session_state["errors_v2"]
    st.subheader("検索結果")
    st.write(f"検索語：**{st.session_state['query_v2']}** ／ 対象期間：{st.session_state['range_v2']} ／ 該当ページ：{len(results)}件")

    if results:
        df = pd.DataFrame([
            {k: r[k] for k in ["日付", "検索元", "ページタイトル", "該当箇所", "詳細ページ"]}
            for r in results
        ])
        st.dataframe(df, use_container_width=True, hide_index=True)
        st.download_button(
            "検索結果をCSVで保存",
            df.to_csv(index=False).encode("utf-8-sig"),
            "schedule_search_results.csv",
            "text/csv",
        )
        for r in results:
            with st.expander(f"{r['日付']} [{r['検索元']}] — {r['ページタイトル'] or '詳細'}"):
                st.markdown(f"[詳細ページを開く]({r['詳細ページ']})")
                st.write(r["該当箇所"])
                st.caption(f"文字コード：{r['文字コード']}")
                if st.session_state["show_text_v2"]:
                    st.text_area("ページ本文", r["本文"], height=300, key=f"body_{r['日付']}_{r['検索元']}")
    else:
        st.warning("検索語に一致するページはありませんでした。")

    if errors:
        st.subheader(f"取得エラー（{len(errors)}件）")
        st.warning("エラーになった日付は確認できていません。「該当なし」とは判定できません。")
        err_df = pd.DataFrame(errors)
        st.dataframe(err_df, use_container_width=True, hide_index=True)
        st.download_button(
            "エラー一覧をCSVで保存",
            err_df.to_csv(index=False).encode("utf-8-sig"),
            "schedule_search_errors.csv",
            "text/csv",
        )

# 月間スケジュール抽出（カスタマイズ済みの日別検索機能はそのまま維持）
st.divider()
st.header("月間スケジュール抽出")
st.write("対象にする曜日・祝日を選び、指定した月のイベントをプレーンテキストにします。")
mc1, mc2 = st.columns(2)
with mc1:
    monthly_year = st.number_input("対象年", min_value=1900, max_value=2200, value=date.today().year, step=1, key="monthly_year")
with mc2:
    monthly_month = st.selectbox("対象月", list(range(1, 13)), index=date.today().month - 1, key="monthly_month")
monthly_url = st.text_input(
    "月間ページURL", value="http://tomo-kaz.com/calendar/webcal.cgi", key="monthly_url"
)
monthly_fixed_params = st.text_input("月間ページの固定パラメータ", value="form=2", key="monthly_fixed_params")

st.caption("抽出対象")
weekday_columns = st.columns(7)
weekday_labels = ["月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日"]
weekday_defaults = [False, False, False, False, True, True, True]
selected_weekdays = []
for i, (col, label, default) in enumerate(zip(weekday_columns, weekday_labels, weekday_defaults)):
    with col:
        if st.checkbox(label, value=default, key=f"monthly_weekday_{i}"):
            selected_weekdays.append(i)
include_holidays = st.checkbox("日本の祝日も含める", value=True, key="monthly_include_holidays")


def make_month_url(base, fixed, year, month):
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
    params.update({"year": str(int(year)), "mon": str(int(month))})
    return base + ("&" if "?" in base else "?") + urlencode(params)


def fetch_month_rows(url, timeout_seconds, forced_encoding):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"
    }
    response = requests.get(url, headers=headers, timeout=timeout_seconds)
    response.raise_for_status()
    decoded, encoding = decode_html(response, forced_encoding)
    soup = BeautifulSoup(decoded, "html.parser")

    def cell_lines(cell):
        raw = re.sub(r"<br\s*/?>", "\n", cell.decode_contents(), flags=re.I)
        frag = BeautifulSoup(raw, "html.parser")
        return [html_lib.unescape(x).strip() for x in frag.get_text("\n").splitlines() if x.strip()]

    rows = []
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["td", "th"], recursive=False)
        if len(cells) < 5:
            continue
        day_match = re.search(r"\d+", cells[0].get_text(" ", strip=True))
        if not day_match:
            continue
        day_num = int(day_match.group())
        weekday_text = cells[1].get_text(" ", strip=True)
        time_lines = cell_lines(cells[3])
        schedule_lines = cell_lines(cells[4])
        rows.append((day_num, weekday_text, time_lines, schedule_lines))
    return rows, encoding, response.status_code


if st.button("月間スケジュールを抽出", type="primary", use_container_width=True):
    if not monthly_url.strip().startswith(("http://", "https://")):
        st.error("月間ページURLは http:// または https:// で始めてください。")
    else:
        month_url = make_month_url(monthly_url.strip(), monthly_fixed_params.strip(), monthly_year, monthly_month)
        try:
            with st.spinner(f"{int(monthly_year)}年{int(monthly_month)}月の表を取得中…"):
                month_rows, month_encoding, month_status = fetch_month_rows(month_url, timeout, encoding_choice)
            output_lines = []
            holiday_dates = {
                date(int(monthly_year), int(monthly_month), d)
                for d in range(1, calendar.monthrange(int(monthly_year), int(monthly_month))[1] + 1)
                if jpholiday.is_holiday(date(int(monthly_year), int(monthly_month), d))
            }
            for day_num, weekday_text, time_lines, schedule_lines in month_rows:
                try:
                    dt = date(int(monthly_year), int(monthly_month), day_num)
                except ValueError:
                    continue
                if dt.weekday() not in selected_weekdays and not (include_holidays and dt in holiday_dates):
                    continue
                if not schedule_lines:
                    continue
                events = []
                for line in schedule_lines:
                    line = re.sub(r"\s*/\s*開催頻度：.*$", "", line).strip()
                    if not line or "命日" in line or "【休業日】" in line:
                        continue
                    if re.fullmatch(r"祝日|文化の日|勤労感謝の日|.*の日", line) and jpholiday.is_holiday(dt):
                        continue
                    events.append(line)
                if not events:
                    continue
                time_text = ""
                for line in time_lines:
                    m = re.search(r"\d{1,2}:\d{2}\s*[～〜~]?", line)
                    if m:
                        time_text = m.group().replace(" ", "")
                        break
                for event in events:
                    holiday_mark = "・祝" if jpholiday.is_holiday(dt) else ""
                    output_lines.append(
                        f"{day_num}（{['月','火','水','木','金','土','日'][dt.weekday()]}{holiday_mark}）{(' ' + time_text) if time_text else ''} {event}".strip()
                    )

            result_text = "\n".join(output_lines)
            st.session_state["monthly_result_text"] = result_text
            st.session_state["monthly_result_display"] = result_text
            st.session_state["monthly_result_label"] = f"{int(monthly_year)}年{int(monthly_month)}月"
            st.session_state["monthly_result_url"] = month_url
            st.session_state["monthly_encoding"] = month_encoding
            st.session_state["monthly_result_count"] = len(output_lines)
        except Exception as e:
            st.error(f"月間スケジュールを取得できませんでした：{type(e).__name__}: {e}")

if "monthly_result_text" in st.session_state:
    st.subheader(f"抽出結果：{st.session_state['monthly_result_label']}")
    st.caption(f"対象ページ：{st.session_state['monthly_result_url']} ／ 文字コード：{st.session_state['monthly_encoding']}")
    if st.session_state["monthly_result_text"]:
        st.text_area(
            "プレーンテキスト（コピーできます）",
            st.session_state["monthly_result_text"],
            height=320,
            key="monthly_result_display",
        )
        st.download_button(
            "テキストファイルで保存",
            st.session_state["monthly_result_text"].encode("utf-8-sig"),
            file_name=f"schedule_{st.session_state['monthly_result_label'].replace('年','_').replace('月','')}.txt",
            mime="text/plain",
        )
    else:
        st.warning("対象となるイベントが見つかりませんでした。取得した表の構造や文字コードを確認してください。")
