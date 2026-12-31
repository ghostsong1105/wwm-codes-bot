"""
codes.yar.gg 새 코드 -> 디스코드 웹후크 자동 전송

설치:
    pip install requests

환경변수:
    DISCORD_WEBHOOK_URL  (필수, --dry-run 제외) 디스코드 웹후크 주소
    STALE_DAYS           (선택, 기본 5)  이 일수 넘게 데이터가 갱신 안 되면 경고
    FAIL_ALERT_COUNT     (선택, 기본 3)  API 요청이 이 횟수만큼 연속 실패하면 경고

사용:
    python wwm_codes_to_discord.py --dry-run   # 디스코드로 안 보내고 결과만 확인
    python wwm_codes_to_discord.py             # 실제 실행 (새 코드만 전송)
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

API_URL = "https://codes-feed.yar.gg/codes.json"
SITE = "https://codes.yar.gg/"
STATE_FILE = Path("seen_codes.json")      # 이미 보낸 코드 목록
ALERT_FILE = Path("alert_state.json")     # 경고 중복 방지용 상태
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "")
STALE_DAYS = float(os.environ.get("STALE_DAYS", "5"))
FAIL_ALERT_COUNT = int(os.environ.get("FAIL_ALERT_COUNT", "3"))

KST = timezone(timedelta(hours=9))
WEEKDAYS = "월화수목금토일"


# ---------- 시간 표시 ----------
def fmt_date(iso: str) -> str:
    """'2026-10-19T06:00:00Z' -> 'KST : 10/19(월) 오후 3시' (한국 시간 기준)"""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(KST)
        ampm = "오전" if dt.hour < 12 else "오후"
        hour12 = dt.hour % 12 or 12
        return f"KST : {dt.month}/{dt.day}({WEEKDAYS[dt.weekday()]}) {ampm} {hour12}시"
    except Exception:
        return ""


# ---------- API ----------
def fetch_active():
    """(활성 코드 {코드: 등록시각}, API의 updatedAt) 반환. 코드는 오래된 것부터."""
    r = requests.get(API_URL, timeout=20, headers={"User-Agent": "wwm-codes-discord-bot"})
    r.raise_for_status()
    data = r.json()
    items = data.get("active", [])
    items.sort(key=lambda x: x.get("addedAt", ""))
    codes = {i["code"].strip(): i.get("addedAt", "") for i in items if i.get("code")}
    return codes, data.get("updatedAt", "")


# ---------- 상태 파일 ----------
def load_seen():
    if STATE_FILE.exists():
        return set(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    return None  # 파일 자체가 없음 = 첫 실행


def save_seen(codes: set) -> None:
    STATE_FILE.write_text(
        json.dumps(sorted(codes), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_alert() -> dict:
    if ALERT_FILE.exists():
        try:
            return json.loads(ALERT_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_alert(state: dict) -> None:
    ALERT_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------- 디스코드 ----------
def post_webhook(payload: dict) -> None:
    for _ in range(3):
        r = requests.post(WEBHOOK, json=payload, timeout=20)
        if r.status_code == 429:  # 속도 제한이면 잠깐 기다렸다 재시도
            time.sleep(float(r.json().get("retry_after", 2)))
            continue
        r.raise_for_status()
        return
    raise RuntimeError("디스코드 전송 실패 (속도 제한)")


def notify(text: str) -> None:
    """경고/복구 알림 (링크 미리보기 없음). 실패해도 본 작업은 계속."""
    try:
        post_webhook({"content": text, "flags": 4})
    except Exception as e:
        print(f"경고 알림 전송 실패: {e}")


def send_discord(code: str, added_at: str = "") -> None:
    date = fmt_date(added_at)
    title = f"새 WWM 코드 ( {date} 추가 )" if date else "새 WWM 코드"
    post_webhook({
        "content": f"🎁 **{title}**\n```\n{code}\n```{SITE}",
        "flags": 4,  # SUPPRESS_EMBEDS: 링크는 보이되 미리보기 카드는 숨김
    })


# ---------- 경고 로직 ----------
def on_fetch_failure(err: Exception, dry: bool) -> None:
    """API 요청 실패가 연속 FAIL_ALERT_COUNT 번 쌓이면 디스코드로 한 번만 경고."""
    state = load_alert()
    state["fail_count"] = state.get("fail_count", 0) + 1
    print(f"API 요청 실패 ({state['fail_count']}회 연속): {type(err).__name__}: {err}")
    if state["fail_count"] >= FAIL_ALERT_COUNT and not state.get("fail_alerted") and not dry:
        notify(
            f"🚨 **WWM 코드 API 요청이 {state['fail_count']}번 연속 실패하고 있어요.**\n"
            f"사이트가 주소를 바꿨거나 서버가 멈췄을 수 있어요. 확인이 필요해요.\n"
            f"사용 중인 주소: {API_URL}\n{SITE}"
        )
        state["fail_alerted"] = True
    if not dry:
        save_alert(state)


def on_fetch_success(dry: bool) -> None:
    state = load_alert()
    if not (state.get("fail_count") or state.get("fail_alerted")):
        return
    if state.get("fail_alerted") and not dry:
        notify("✅ WWM 코드 API 요청이 다시 정상으로 돌아왔어요.")
    state.pop("fail_count", None)
    state.pop("fail_alerted", None)
    if not dry:
        save_alert(state)


def check_stale(updated_at: str, dry: bool) -> None:
    """API 데이터가 STALE_DAYS 넘게 갱신되지 않으면 디스코드로 한 번만 경고."""
    try:
        updated = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except Exception:
        print("updatedAt 을 읽지 못했습니다 (API 구조가 바뀌었을 수 있음)")
        return
    age_days = (datetime.now(timezone.utc) - updated).total_seconds() / 86400
    state = load_alert()
    alerted = state.get("stale_updatedAt")
    print(f"API 마지막 갱신: {fmt_date(updated_at)} ({age_days:.1f}일 전)")

    if age_days > STALE_DAYS:
        if alerted != updated_at and not dry:
            notify(
                f"⚠️ **WWM 코드 API가 {int(age_days)}일째 갱신되지 않았어요.**\n"
                f"마지막 갱신: {fmt_date(updated_at)}\n"
                f"사이트가 API 주소를 바꿨거나 데이터가 멈췄을 수 있어요. 확인이 필요해요.\n{SITE}"
            )
            state["stale_updatedAt"] = updated_at
            save_alert(state)
    elif alerted and not dry:
        notify("✅ WWM 코드 API 갱신이 다시 확인됐어요.")
        state.pop("stale_updatedAt", None)
        save_alert(state)


# ---------- 메인 ----------
def main():
    dry = "--dry-run" in sys.argv

    try:
        active, updated_at = fetch_active()
    except Exception as e:
        on_fetch_failure(e, dry)
        sys.exit(1)  # Actions 에서 빨간 ❌ 로 표시되도록 실패로 종료
    on_fetch_success(dry)
    check_stale(updated_at, dry)
    print(f"활성 코드 {len(active)}개")

    seen = load_seen()
    if seen is None:
        print("첫 실행: 기존 코드는 전송하지 않고 저장만 합니다.")
        if not dry:
            save_seen(set(active))
        return

    new = [c for c in active if c not in seen]
    print(f"새 코드 {len(new)}개: {new}")
    if dry or not new:
        return

    for code in new:
        send_discord(code, active[code])
        # 전송에 성공한 코드만 기록 (실패 시 다음 실행에서 재시도)
        seen.add(code)
        save_seen(seen)
        time.sleep(1)  # 웹후크 속도 제한 방지


if __name__ == "__main__":
    if not WEBHOOK and "--dry-run" not in sys.argv:
        sys.exit("DISCORD_WEBHOOK_URL 환경변수를 설정하세요.")
    main()
