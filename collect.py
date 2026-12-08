#!/usr/bin/env python3
"""한국투자증권(KIS) REST API로 당일 종가 기준 스크리닝 데이터를 모아 data/latest.json 으로 저장한다.

환경변수: KIS_APP_KEY, KIS_APP_SECRET (GitHub Secrets 로 주입. 절대 출력·커밋하지 않는다)
주의: 이 스크립트는 KIS 공식 문서의 엔드포인트·필드명을 기억에 의존해 작성했다.
      실전 도메인(openapi.koreainvestment.com:9443)을 쓰므로 실전 App Key 가 필요하다.
"""
import datetime as dt
import json
import os
import sys
import time

import requests

BASE = "https://openapi.koreainvestment.com:9443"
KST = dt.timezone(dt.timedelta(hours=9))
SESSION = requests.Session()
SLEEP = 0.15  # 호출 간격(초). 초당 호출 제한 대비

# 조건 기준값 (예약 작업 지시문과 동일)
BODY_MIN = 7.0          # 몸통 +7% 이상
CHG_MIN = 10.0          # 전일 대비 +10% 이상
NEAR_HIGH = 0.03        # 종가가 고가 대비 -3% 이내
TURN_MIN_EOK = 2000.0   # 거래대금 2,000억 원 이상
VOL_MIN = 3_000_000     # 거래량 300만 주 이상
PREVVOL_MIN = 300.0     # 전일 대비 거래량 300% 이상
NEAR_LOW_PCT = 30.0     # 52주 저가 대비 +30% 이내
DD60_PCT = -30.0        # 60거래일 고점 대비 -30% 이하


def num(x, default=0.0):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return default


def get_token(key, secret):
    r = SESSION.post(f"{BASE}/oauth2/tokenP", json={
        "grant_type": "client_credentials", "appkey": key, "appsecret": secret}, timeout=10)
    r.raise_for_status()
    return r.json()["access_token"]


def api(path, tr_id, params, ctx, optional=False):
    headers = {"authorization": f"Bearer {ctx['token']}", "appkey": ctx["key"],
               "appsecret": ctx["secret"], "tr_id": tr_id, "custtype": "P"}
    last = None
    for _ in range(3):
        time.sleep(SLEEP)
        try:
            r = SESSION.get(BASE + path, headers=headers, params=params, timeout=10)
            j = r.json()
        except Exception as e:  # 네트워크·JSON 오류
            last = str(e)
            time.sleep(1)
            continue
        if r.status_code == 200 and j.get("rt_cd") == "0":
            return j
        last = f"{r.status_code} {j.get('msg_cd')} {j.get('msg1')}"
        if j.get("msg_cd") == "EGW00201":  # 초당 거래건수 초과
            time.sleep(1)
            continue
        break
    if optional:
        print(f"[경고] {path} 실패: {last}", file=sys.stderr)
        return None
    raise RuntimeError(f"{path} 실패: {last}")


def item_code(r):
    """랭킹 응답의 종목코드 필드명이 API마다 다르다(stck_shrn_iscd / mksc_shrn_iscd / 기타)."""
    for k in ("stck_shrn_iscd", "mksc_shrn_iscd", "stck_cd", "iscd"):
        v = str(r.get(k) or "").strip()
        if len(v) == 6:
            return v
    return None


def ranking_fluct(market, ctx):
    p = {"fid_cond_mrkt_div_code": "J", "fid_cond_scr_div_code": "20170", "fid_input_iscd": market,
         "fid_rank_sort_cls_code": "0", "fid_input_cnt_1": "0", "fid_prc_cls_code": "0",
         "fid_input_price_1": "", "fid_input_price_2": "", "fid_vol_cnt": "",
         "fid_trgt_cls_code": "0", "fid_trgt_exls_cls_code": "0", "fid_div_cls_code": "0",
         "fid_rsfl_rate1": "", "fid_rsfl_rate2": ""}
    j = api("/uapi/domestic-stock/v1/ranking/fluctuation", "FHPST01700000", p, ctx, optional=True)
    return (j or {}).get("output", [])


def ranking_turnover(ctx):
    p = {"FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "20171", "FID_INPUT_ISCD": "0000",
         "FID_DIV_CLS_CODE": "0", "FID_BLNG_CLS_CODE": "3", "FID_TRGT_CLS_CODE": "111111111",
         "FID_TRGT_EXLS_CLS_CODE": "0000000000", "FID_INPUT_PRICE_1": "", "FID_INPUT_PRICE_2": "",
         "FID_VOL_CNT": "", "FID_INPUT_DATE_1": ""}
    j = api("/uapi/domestic-stock/v1/quotations/volume-rank", "FHPST01710000", p, ctx, optional=True)
    return (j or {}).get("output", [])


def index_info(code, ctx):
    p = {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code}
    j = api("/uapi/domestic-stock/v1/quotations/inquire-index-price", "FHPUP02100000", p, ctx, optional=True)
    o = (j or {}).get("output") or {}
    return {"close": num(o.get("bstp_nmix_prpr")), "chg": num(o.get("bstp_nmix_prdy_ctrt"))}


def price_info(code, ctx):
    p = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code}  # J = KRX 정규장(NXT 제외)
    return api("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100", p, ctx)["output"]


def daily_rows(code, today, ctx):
    start = (today - dt.timedelta(days=150)).strftime("%Y%m%d")
    p = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
         "FID_INPUT_DATE_2": today.strftime("%Y%m%d"), "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0"}
    j = api("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100", p, ctx, optional=True)
    rows = [r for r in (j or {}).get("output2", []) if r.get("stck_bsop_date")]
    rows.sort(key=lambda r: r["stck_bsop_date"], reverse=True)  # 최신순
    return rows


def investor_row(code, ctx):
    p = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code}
    j = api("/uapi/domestic-stock/v1/quotations/inquire-investor", "FHKST01010900", p, ctx, optional=True)
    rows = (j or {}).get("output") or []
    if not rows:
        return None
    r = rows[0]
    return {"date": r.get("stck_bsop_date"), "foreign": int(num(r.get("frgn_ntby_qty"))),
            "inst": int(num(r.get("orgn_ntby_qty"))), "person": int(num(r.get("prsn_ntby_qty")))}


def evaluate(o, rows, market_chg):
    """순수 계산 함수: 가격 응답(o)과 일봉(rows, 최신순)으로 조건 1·2 판정."""
    close, openp, high = num(o.get("stck_prpr")), num(o.get("stck_oprc")), num(o.get("stck_hgpr"))
    chg = num(o.get("prdy_ctrt"))
    vol = num(o.get("acml_vol"))
    turn_eok = num(o.get("acml_tr_pbmn")) / 1e8
    low52 = num(o.get("w52_lwpr"))
    body = (close / openp - 1) * 100 if openp else None
    gap_high = (close / high - 1) * 100 if high else None
    near_high = high > 0 and close >= high * (1 - NEAR_HIGH)
    vslow = (close / low52 - 1) * 100 if low52 else None
    last60 = rows[:60]
    dd60 = (close / max(num(r["stck_hgpr"]) for r in last60) - 1) * 100 if last60 else None
    prevvol = None
    if len(rows) >= 2 and num(rows[1].get("acml_vol")) > 0:
        prevvol = vol / num(rows[1]["acml_vol"]) * 100
    why1 = []
    if chg < CHG_MIN: why1.append(f"등락률 {chg:+.2f}%")
    if body is None or body < BODY_MIN: why1.append(f"몸통 {0 if body is None else body:+.2f}%")
    if not near_high: why1.append(f"고가 대비 {0 if gap_high is None else gap_high:.2f}%")
    if turn_eok < TURN_MIN_EOK: why1.append(f"거래대금 {turn_eok:,.1f}억")
    why2 = []
    if chg < CHG_MIN or body is None or body < BODY_MIN or not near_high: why2.append("장대양봉 미충족")
    if vol < VOL_MIN: why2.append(f"거래량 {int(vol):,}주")
    if prevvol is None or prevvol < PREVVOL_MIN: why2.append(f"전일비 {0 if prevvol is None else prevvol:,.0f}%")
    bottom = (vslow is not None and vslow <= NEAR_LOW_PCT) or (dd60 is not None and dd60 <= DD60_PCT)
    if not bottom: why2.append("바닥권 아님")
    return {
        "close": close, "chg": chg, "excess": round(chg - market_chg, 2) if market_chg is not None else None,
        "open": openp, "high": high, "low": num(o.get("stck_lwpr")), "body": round(body, 2) if body is not None else None,
        "gap_to_high": round(gap_high, 2) if gap_high is not None else None,
        "volume": int(vol), "prevvol_pct": round(prevvol, 1) if prevvol is not None else None,
        "turnover_eok": round(turn_eok, 1), "mcap_eok": num(o.get("hts_avls")),
        "turn_over_mcap_pct": round(turn_eok / num(o.get("hts_avls")) * 100, 2) if num(o.get("hts_avls")) else None,
        "low52": low52, "vslow_pct": round(vslow, 1) if vslow is not None else None,
        "high52": num(o.get("w52_hgpr")), "dd60_pct": round(dd60, 1) if dd60 is not None else None,
        "per": o.get("per"), "pbr": o.get("pbr"),
        "flags": {"temp_stop": o.get("temp_stop_yn"), "warn_code": o.get("mrkt_warn_cls_code"),
                  "caution": o.get("invt_caful_yn"), "short_over": o.get("short_over_yn"),
                  "managed": o.get("mang_issu_cls_code")},
        "cond1": "충족 (장종료 확인)" if not why1 else "미충족 (" + ", ".join(why1) + ")",
        "cond2": "충족 (장종료 확인)" if not why2 else "미충족 (" + ", ".join(why2) + ")",
    }


def main():
    key, secret = os.environ["KIS_APP_KEY"], os.environ["KIS_APP_SECRET"]
    now = dt.datetime.now(KST)
    today = now.date()
    t0 = time.time()
    DEADLINE = 480  # 전체 8분 넘으면 지금까지 모은 것만 저장
    print("[진행] 토큰 발급", flush=True)
    ctx = {"key": key, "secret": secret, "token": get_token(key, secret)}
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(out_dir, exist_ok=True)

    print("[진행] 지수 조회", flush=True)
    kospi, kosdaq = index_info("0001", ctx), index_info("1001", ctx)
    # 휴장 판별: 삼성전자 일봉의 최신 일자가 오늘이 아니면 휴장
    probe = daily_rows("005930", today, ctx)
    result = {"date": today.isoformat(), "generated_at": now.isoformat(timespec="seconds"),
              "source": "KIS Open API (KRX 정규장)", "indices": {"KOSPI": kospi, "KOSDAQ": kosdaq}}
    if not probe or probe[0]["stck_bsop_date"] != today.strftime("%Y%m%d"):
        result.update({"market_open": False, "candidates": []})
    else:
        result["market_open"] = True
        result["after_close"] = now.hour * 60 + now.minute >= 15 * 60 + 40  # 15:40 이후면 종가 확정
        print("[진행] 후보 발굴(등락률·거래대금 순위)", flush=True)
        cands = {}
        for mk in ("0001", "1001"):
            for r in ranking_fluct(mk, ctx):
                code = item_code(r)
                if code and num(r.get("prdy_ctrt")) >= CHG_MIN:
                    cands[code] = {"name": r.get("hts_kor_isnm"), "market": "코스피" if mk == "0001" else "코스닥"}
        for r in ranking_turnover(ctx):  # 거래대금 상위 중 +10% 이상 (대형주 누락 방지)
            code = item_code(r)
            if code and num(r.get("prdy_ctrt")) >= CHG_MIN:
                cands.setdefault(code, {"name": r.get("hts_kor_isnm"), "market": None})
        print(f"[진행] 후보 {len(cands)}건 상세 조회", flush=True)
        rows_out = []
        for i, (code, meta) in enumerate(cands.items(), 1):
            if time.time() - t0 > DEADLINE:
                result["truncated"] = f"제한시간 초과로 {i-1}/{len(cands)}건까지만 조회"
                print("[경고] " + result["truncated"], file=sys.stderr, flush=True)
                break
            print(f"[진행] {i}/{len(cands)} {code} {meta['name']}", flush=True)
            try:
                o = price_info(code, ctx)
            except Exception as e:  # 한 종목 실패가 전체를 막지 않게
                print(f"[경고] {code} 시세 실패: {e}", file=sys.stderr)
                result.setdefault("errors", []).append({"code": code, "error": str(e)[:200]})
                continue
            if meta["market"] is None:
                meta["market"] = "코스피" if "KOSPI" in str(o.get("rprs_mrkt_kor_name", "")).upper() else "코스닥"
            mchg = (kospi if meta["market"] == "코스피" else kosdaq)["chg"]
            rows_d = daily_rows(code, today, ctx)
            ev = evaluate(o, rows_d, mchg)
            # 마감 후 조회값(현재가 API)과 일봉 API 값을 나란히 저장: NXT·시간외 영향 점검용
            t0row = rows_d[0] if rows_d and rows_d[0].get("stck_bsop_date") == today.strftime("%Y%m%d") else None
            if t0row:
                ev["chart_close"] = num(t0row.get("stck_clpr"))
                ev["chart_turnover_eok"] = round(num(t0row.get("acml_tr_pbmn")) / 1e8, 1)
                ev["chart_volume"] = int(num(t0row.get("acml_vol")))
                ev["price_mismatch"] = ev["chart_close"] != ev["close"]
            ev.update({"code": code, "name": meta["name"], "market": meta["market"],
                       "sector": o.get("bstp_kor_isnm"), "investor": investor_row(code, ctx)})
            rows_out.append(ev)
        rows_out.sort(key=lambda r: r["turnover_eok"], reverse=True)
        result["candidates"] = rows_out
        result["note"] = "랭킹 API는 상위 30건만 반환하므로 +10% 종목이 30개를 넘으면 일부가 빠질 수 있다."
    text = json.dumps(result, ensure_ascii=False, indent=1)
    for name in ("latest.json", f"{today.isoformat()}.json"):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            f.write(text)
    print(f"완료: 후보 {len(result.get('candidates', []))}건, 장 {'열림' if result['market_open'] else '휴장'}")


if __name__ == "__main__":
    main()
