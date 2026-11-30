# -*- coding: utf-8 -*-
"""
세력 매집 레이더 — 텔레그램 알림 봇 (v2)
- 바이낸스 USDT 마켓 상위 코인을 4시간봉 기준으로 스캔
- 7개 매집 신호를 100점 만점으로 점수화, 4단계 분류
- 단계 상승(→③, →④) 시에만 텔레그램 알림 (중복 방지: state 파일)
- GitHub Actions 스케줄 실행용 (환경변수: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)

v2 변경
- 시세 주소를 지역 제한 없는 미러(data-api.binance.vision)로 변경
- ④단계(발사트리거)는 매집점수 35점 이상일 때만 인정 (급등 추격 신호 제거)
- OBV 괴리를 '평균거래량 대비 캔들당 순매집량'으로 정규화
"""
import os, re, json, time, math, sys
from datetime import datetime, timezone, timedelta
import requests

# ================= 설정 =================
TOP_N           = 80          # 거래대금 상위 N개
INTERVAL        = "4h"        # 분석 봉
KLINES          = 200
ALERT_MIN_STAGE = 3           # 이 단계 이상 진입 시 알림 (3=압축완료, 4=발사트리거)
COOLDOWN_HOURS  = 24          # 같은 코인·같은 단계 재알림 쿨다운
STATE_FILE      = "state/whale_state.json"
MIN_QUOTE_VOL   = 3_000_000   # 24h 거래대금 최소 (USDT)

SPOT = "https://data-api.binance.vision"
FAPI = "https://fapi.binance.com"
EXCLUDE = re.compile(r"^(USDC|FDUSD|TUSD|BUSD|DAI|EUR|GBP|AUD|TRY|BRL|USDP|PAXG|WBTC|WBETH|USD1|XUSD)USDT$")
LEVER   = re.compile(r"(UP|DOWN|BULL|BEAR)USDT$")

KST = timezone(timedelta(hours=9))

# ================= 유틸 =================
S = requests.Session()
S.headers["User-Agent"] = "whale-radar/2.0"

def jget(url, params=None, retries=3):
    for i in range(retries):
        try:
            r = S.get(url, params=params, timeout=15)
            if r.status_code == 429:
                time.sleep(10 * (i + 1)); continue
            r.raise_for_status()
            return r.json()
        except Exception:
            if i == retries - 1: raise
            time.sleep(2 * (i + 1))

def raw_slope(arr):
    n = len(arr)
    if n < 3: return 0.0
    mean = sum(arr) / n
    num = den = 0.0
    for i, v in enumerate(arr):
        x = i - (n - 1) / 2
        num += x * (v - mean); den += x * x
    return num / den

def lin_slope(arr):
    """정규화 선형회귀 기울기 (%/캔들)"""
    mean = sum(arr) / len(arr)
    return raw_slope(arr) / abs(mean) * 100 if mean else 0.0

def sma(arr, p, i): return sum(arr[i - p + 1:i + 1]) / p
def stdev(arr, p, i, m):
    return math.sqrt(sum((v - m) ** 2 for v in arr[i - p + 1:i + 1]) / p)

# ================= 분석 =================
def analyze(sym, kl, oi_chg, funding):
    N = len(kl)
    o  = [float(k[1]) for k in kl]; h = [float(k[2]) for k in kl]
    l  = [float(k[3]) for k in kl]; c = [float(k[4]) for k in kl]
    v  = [float(k[5]) for k in kl]; tb = [float(k[9]) for k in kl]
    look = min(42, N - 1)

    # 1) OBV 괴리 (0~25): 캔들당 순매집량이 평균거래량의 몇 %인가
    obv = [0.0]
    for i in range(1, N):
        obv.append(obv[-1] + (v[i] if c[i] > c[i-1] else -v[i] if c[i] < c[i-1] else 0))
    avg_v_look = (sum(v[-look:]) / look) or 1e-12
    obv_norm = raw_slope(obv[-look:]) / avg_v_look
    prc_s = lin_slope(c[-look:])
    obv_div = 0.0
    if obv_norm > 0.08 and abs(prc_s) < 0.15:
        obv_div = min(25, (obv_norm - 0.08) * 85)
    elif obv_norm > 0.15 and prc_s > 0:
        obv_div = min(18, (obv_norm - 0.15) * 60)
    obv_div = max(0, round(obv_div))

    # 2) 거래량 추세 (0~15)
    v_recent = sum(v[-20:]) / 20
    v_prior  = (sum(v[-80:-20]) / 60) or 1
    v_ratio  = v_recent / v_prior
    vol_trend = max(0, min(15, round((v_ratio - 1) * 25)))

    # 3) 변동성 압축 (0~15)
    P = 20; widths = []
    for i in range(P, N):
        m = sma(c, P, i); widths.append(4 * stdev(c, P, i, m) / m)
    cur_w = widths[-1]
    pct = sum(1 for w in widths if w < cur_w) / len(widths)
    squeeze_pct = round((1 - pct) * 100)
    squeeze = round(max(0, (1 - pct) - 0.5) * 30)

    # 4) 테이커 매수 우위 (0~15)
    tbs, tvs = sum(tb[-30:]), sum(v[-30:])
    taker_r = tbs / tvs if tvs else 0.5
    taker_pts = max(0, min(15, round((taker_r - 0.5) * 150)))

    # 5) 흡수 캔들 (0~10)
    v_avg = sum(v[-60:]) / 60
    absorb = 0
    for i in range(N - 30, N):
        body = abs(c[i] - o[i]); rng = (h[i] - l[i]) or 1e-12
        low_tail = min(o[i], c[i]) - l[i]
        if v[i] > v_avg * 1.8 and (body / rng < 0.35 or low_tail / rng > 0.5):
            absorb += 1
    absorb_pts = min(10, absorb * 2)

    # 6) OI 증가 + 횡보 (0~10)
    oi_pts = 0
    if oi_chg is not None:
        if oi_chg > 0.05 and abs(prc_s) < 0.2: oi_pts = min(10, round(oi_chg * 60))
        elif oi_chg > 0.10: oi_pts = min(7, round(oi_chg * 35))

    # 7) 펀딩비 (0~10)
    fund_pts = 0
    if funding is not None:
        if funding <= 0: fund_pts = 10
        elif funding < 0.0001: fund_pts = 7
        elif funding < 0.0003: fund_pts = 3

    score = obv_div + vol_trend + squeeze + taker_pts + absorb_pts + oi_pts + fund_pts

    # 단계 판정
    box_hi = max(h[-look:-1]); box_lo = min(l[-look:-1])
    last = c[-1]
    broke_out = last > box_hi
    vol_spike = v[-1] > v_avg * 2 or v[-2] > v_avg * 2
    squeeze_released = len(widths) > 3 and cur_w > widths[-4] * 1.5

    stage = 1
    if score >= 35: stage = 2
    if score >= 50 and squeeze_pct >= 60: stage = 3
    if (broke_out and vol_spike and score >= 35) or (score >= 45 and squeeze_released and prc_s > 0.1):
        stage = 4

    chg7 = (last / c[max(0, N - 43)] - 1) * 100

    return dict(symbol=sym.replace("USDT", ""), pair=sym, score=score, stage=stage,
                obv_div=obv_div, vol_trend=vol_trend, v_ratio=round(v_ratio, 2),
                squeeze=squeeze_pct, taker=round(taker_r * 100, 1),
                absorb=absorb, oi_chg=oi_chg, funding=funding,
                chg7=round(chg7, 1), box_hi=box_hi, box_lo=box_lo,
                broke_out=broke_out, vol_spike=vol_spike, price=last)

# ================= 텔레그램 =================
def tg_send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat  = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[경고] 텔레그램 환경변수 없음 — 메시지 출력만:\n", text)
        return
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True}, timeout=15)
    if not r.ok:
        print("[텔레그램 실패]", r.text)
    else:
        print("[텔레그램 전송 완료]")

def fp(x):
    return f"{x:,.6g}" if x < 1 else f"{x:,.4g}" if x < 1000 else f"{x:,.0f}"

def format_alert(r, prev_stage):
    icon = "🚨" if r["stage"] == 4 else "⏳"
    name = {3: "압축완료 · 발사 대기", 4: "발사 트리거 발생"}[r["stage"]]
    lines = [
        f"{icon} <b>{r['symbol']}</b> — {name}  (단계 {prev_stage or '–'}→{r['stage']})",
        f"매집점수 <b>{r['score']}/100</b> · 현재가 ${fp(r['price'])} · 7일 {r['chg7']:+.1f}%",
        f"├ OBV괴리 {r['obv_div']}/25 · 거래량 ×{r['v_ratio']} · 압축 {r['squeeze']}%",
        f"├ 매수우위 {r['taker']}% · 흡수캔들 {r['absorb']}회",
    ]
    oi = f"{r['oi_chg']*100:+.1f}%" if r["oi_chg"] is not None else "–"
    fd = f"{r['funding']*100:.4f}%" if r["funding"] is not None else "–"
    lines.append(f"├ OI {oi} · 펀딩 {fd}")
    if r["stage"] == 4:
        trig = " + ".join(filter(None, ["박스돌파" if r["broke_out"] else "",
                                        "거래량급증" if r["vol_spike"] else ""])) or "압축해제"
        lines.append(f"└ 트리거: {trig} · 박스상단 ${fp(r['box_hi'])}")
    else:
        lines.append(f"└ 감시선: 박스상단 <b>${fp(r['box_hi'])}</b> 돌파+거래량 2배 시 발사 판정")
    return "\n".join(lines)

# ================= 상태 관리 =================
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f: return json.load(f)
    except Exception: return {}

def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)

# ================= 메인 =================
def main():
    now = datetime.now(KST)
    print(f"=== 세력 매집 레이더 스캔 {now:%Y-%m-%d %H:%M} KST ===")

    tickers = jget(f"{SPOT}/api/v3/ticker/24hr")
    pairs = sorted(
        (t for t in tickers if t["symbol"].endswith("USDT")
         and not EXCLUDE.search(t["symbol"]) and not LEVER.search(t["symbol"])
         and float(t["quoteVolume"]) > MIN_QUOTE_VOL),
        key=lambda t: -float(t["quoteVolume"]))[:TOP_N]
    pairs = [t["symbol"] for t in pairs]
    print(f"유니버스: {len(pairs)}개")

    fund_map, oi_syms = {}, set()
    try:
        for p in jget(f"{FAPI}/fapi/v1/premiumIndex"):
            fund_map[p["symbol"]] = float(p["lastFundingRate"]); oi_syms.add(p["symbol"])
    except Exception as e:
        print("[선물 데이터 생략]", e)

    results = []
    for i, sym in enumerate(pairs):
        try:
            kl = jget(f"{SPOT}/api/v3/klines",
                      {"symbol": sym, "interval": INTERVAL, "limit": KLINES})
            if len(kl) < 100: continue
            oi_chg = None
            if sym in oi_syms:
                try:
                    per = "1d" if INTERVAL == "1d" else "4h"
                    oi = jget(f"{FAPI}/futures/data/openInterestHist",
                              {"symbol": sym, "period": per, "limit": 30})
                    if len(oi) > 5:
                        oi_chg = float(oi[-1]["sumOpenInterest"]) / float(oi[0]["sumOpenInterest"]) - 1
                except Exception: pass
            results.append(analyze(sym, kl, oi_chg, fund_map.get(sym)))
        except Exception as e:
            print(f"[스킵] {sym}: {e}")
        if i % 10 == 9: time.sleep(1)

    results.sort(key=lambda r: -r["score"])
    counts = {s: sum(1 for r in results if r["stage"] == s) for s in (1, 2, 3, 4)}
    print(f"분석 {len(results)}개 · 단계분포 ①{counts[1]} ②{counts[2]} ③{counts[3]} ④{counts[4]}")

    # ---- 알림 판정 ----
    state = load_state()
    now_iso = now.isoformat()
    alerts = []
    for r in results:
        if r["stage"] < ALERT_MIN_STAGE: continue
        prev = state.get(r["pair"], {})
        prev_stage = prev.get("stage", 0)
        last_alert = prev.get("alerted_at")
        stage_up = r["stage"] > prev_stage
        cooled = True
        if last_alert and prev.get("alert_stage") == r["stage"]:
            cooled = (now - datetime.fromisoformat(last_alert)) > timedelta(hours=COOLDOWN_HOURS)
        if stage_up or (cooled and prev.get("alert_stage") != r["stage"]):
            alerts.append((r, prev_stage))
            state[r["pair"]] = {"stage": r["stage"], "alerted_at": now_iso,
                                "alert_stage": r["stage"], "score": r["score"]}
        else:
            state.setdefault(r["pair"], {})["stage"] = r["stage"]

    # 단계가 내려간 코인은 상태 갱신 (재진입 시 다시 알림 가능)
    for r in results:
        if r["pair"] in state and r["stage"] < state[r["pair"]].get("stage", 0):
            state[r["pair"]]["stage"] = r["stage"]

    if alerts:
        head = (f"📡 <b>세력 매집 레이더</b> · {now:%m/%d %H:%M} KST · {INTERVAL}봉\n"
                f"③압축완료 {counts[3]}개 · ④발사트리거 {counts[4]}개\n" + "─" * 22)
        body = "\n\n".join(format_alert(r, p) for r, p in alerts[:12])
        tail = f"\n\n…외 {len(alerts)-12}건" if len(alerts) > 12 else ""
        tg_send(head + "\n" + body + tail +
                "\n\n<i>확률적 신호이며 상승을 보장하지 않습니다. 하방 이탈 가능성 상존.</i>")
        print(f"알림 발송: {len(alerts)}건 →", ", ".join(r["symbol"] for r, _ in alerts))
    else:
        print("신규 알림 없음")

    # 오전 8~9시(KST) 실행분에는 매집 랭킹 TOP10 요약
    if now.hour in (8, 9) and results:
        msg = [f"🌅 <b>오전 매집 랭킹 TOP10</b> · {now:%m/%d} · {INTERVAL}봉"]
        for i, r in enumerate(results[:10], 1):
            st_icon = ["", "①", "②", "③", "④"][r["stage"]]
            msg.append(f"{i}. {st_icon} <b>{r['symbol']}</b> {r['score']}점 · 압축{r['squeeze']}% · 7일{r['chg7']:+.1f}%")
        tg_send("\n".join(msg))

    save_state(state)
    print("상태 저장 완료")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("[치명적 오류]", e)
        sys.exit(1)
