#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tick.py —— 自包含的 Telegram 频道发帖机器人（单文件，只用标准库）

设计目标：把这个文件 + pool.json + covers/ 交给任何「能跑 Python、能定时、能存密钥」的
线上环境（GitHub Actions / 云主机 / 云 agent 的代码执行器），配两个环境变量就能自己干活，
不依赖本机任何路径、数据库或 Node。

每次调用 = 一个 tick：
  1. 判断是否在时间窗内（默认 07:00–23:00 Asia/Shanghai）
  2. 读 state.json，算出还没发过的资源（按 url 去重）
  3. 按间隔闸（正常 12–26 分 / 积压 8–15 分）决定这一轮发不发
  4. 发 1 条 sendPhoto（封面 + 文案 + 两个按钮），失败按规则退让
  5. 原子写 state.json 台账

环境变量：
  TG_BOT_TOKEN      必填（dry-run 可不填）。机器人必须是频道管理员。
  TG_CHAT_ID        默认 -1003725287567
  TG_CHANNEL_LINK   默认 https://t.me/kuake0007   用于订阅页脚与按钮

参数：
  --dry-run     只算计划，不发、不写台账（用来验证线上环境是否通了）
  --next        跳过间隔闸，立刻发下一条（手动补发用）
  --date YYYY-MM-DD  覆盖「今天」（测试用）

输出：单行 JSON 计划/结果，适合在 Actions 日志或 cron 邮件里直接看。
退出码：0 = 正常（含 gapBlocked / 不在时间窗 / 无待发）；1 = 硬失败（缺 token 等）。
"""
import argparse
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
POOL_PATH = os.path.join(HERE, "pool.json")
STATE_PATH = os.path.join(HERE, "state.json")
COVER_ROOT = HERE

API_BASE = (os.environ.get("TG_API_BASE") or "https://api.telegram.org").rstrip("/") + "/bot{token}/{method}"

# ── 节奏与口径（与本机调度保持一致，改这里就是改行为）────────────────────────
TZ = timezone(timedelta(hours=8))      # Asia/Shanghai，避免依赖 tzdata
WINDOW_START_H = 7
WINDOW_END_H = 23
DAILY_TARGET = 10
MAX_PER_RUN = 1
SLOTS_PER_HOUR = 4
GAP_JITTER = (12, 26)                  # 正常间隔（分钟）
GAP_JITTER_BACKLOG = (8, 15)           # 积压时间隔
PRE_POST_DELAY_MAX_S = 90
CAPTION_LIMIT = 860                    # 给订阅页脚留余量，稳过 Telegram 1024

URL_RE = re.compile(r"https?://[^\s，,。；;）)】\]]+")
KUAKE_RE = re.compile(r"^https://pan\.quark\.cn/s/[0-9a-z]{6,}$", re.I)


# ── 文案 ────────────────────────────────────────────────────────────────────
def truncate_keep_url(text, limit):
    """按预算截断正文，但完整保住链接（链接被切 = 帖子废掉）。"""
    if not text or len(text) <= limit:
        return text
    urls = URL_RE.findall(text)
    if not urls:
        return text[:limit]
    body = URL_RE.sub("", text).strip()
    body = re.sub(r"[（(]?\s*链接\s*[:：]\s*(?=\n|$)", "", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    url_tail = "\n".join(dict.fromkeys(urls))
    budget = limit - len(url_tail) - 1
    if budget < 40:
        return url_tail[:limit]
    if len(body) > budget:
        body = body[:budget].rstrip() + "…"
    return (body + "\n" + url_tail).strip()


def build_caption(text, channel_link):
    footer = "\n➖➖➖➖➖➖\n📢 订阅频道，每天 10+ 条新资源：" + channel_link
    cap = truncate_keep_url(text or "", CAPTION_LIMIT)
    return (cap + footer) if cap else footer.lstrip("\n")


def build_markup(url, channel_link):
    rows = []
    if KUAKE_RE.match(str(url or "").strip()):
        rows.append([{"text": "📥 转存这份资源", "url": url}])
    rows.append([{"text": "📢 订阅频道 · 每天更新", "url": channel_link}])
    return json.dumps({"inline_keyboard": rows}, ensure_ascii=False)


# ── Bot API ────────────────────────────────────────────────────────────────
MIME_BY_EXT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".webp": "image/webp"}


def mime_of(path):
    return MIME_BY_EXT.get(os.path.splitext(path)[1].lower(), "image/png")


def api(token, method, payload=None, files=None, timeout=40):
    url = API_BASE.format(token=token, method=method)
    if files is None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    else:
        boundary = "----tgkitboundary"
        parts = []
        for k, v in (payload or {}).items():
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                          % (boundary, k, v)).encode("utf-8"))
        for field, path, mime in files:
            with open(path, "rb") as f:
                blob = f.read()
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"cover\"\r\n"
                          "Content-Type: %s\r\n\r\n" % (boundary, field, mime)).encode("utf-8") + blob + b"\r\n")
        parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
        data = b"".join(parts)
        req = urllib.request.Request(url, data=data, headers={
            "Content-Type": "multipart/form-data; boundary=%s" % boundary})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ── 台账 ───────────────────────────────────────────────────────────────────
def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json_atomic(path, doc):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def today_str(now):
    return now.astimezone(TZ).strftime("%Y-%m-%d")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--next", action="store_true")
    ap.add_argument("--date", default="")
    ap.add_argument("--now", default="", help="覆盖当前时间（ISO8601，测试时间窗用）")
    ap.add_argument("--digest", action="store_true",
                    help="只发「今日资源速览」一条（按天幂等，不会重复发）")
    args = ap.parse_args()

    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    chat_id = (os.environ.get("TG_CHAT_ID") or "-1003725287567").strip()
    channel_link = (os.environ.get("TG_CHANNEL_LINK") or "https://t.me/kuake0007").strip()

    if args.now:
        now = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        now = now.replace(tzinfo=now.tzinfo or timezone.utc).astimezone(timezone.utc)
    else:
        now = datetime.now(timezone.utc)
    local = now.astimezone(TZ)
    date = args.date or today_str(now)
    hour = local.hour + local.minute / 60.0

    # ── 今日速览（独立分支：不参与发帖节奏，一天最多一条）───────────────────────
    if args.digest:
        state = read_json(STATE_PATH, None) or {"version": 1, "posted": []}
        posted = state.get("posted") or []
        today_rows = [p for p in posted
                      if p.get("status") == "confirmed"
                      and str(p.get("at") or "").startswith(date)]
        sent = state.get("digestSent") or {}
        if today_rows and date not in sent:
            lines = ["📊 今日资源速览（%s）：%d 条带封面新资源" % (date, len(today_rows))]
            for p in today_rows[-8:]:
                t = (p.get("title") or "").strip()
                if t:
                    lines.append("· %s" % t)
            lines.append("\n📚 全部资源按分类翻这里（每天更新）："
                         + channel_link.rstrip("/") + "/quark-pan-resources/")
            try:
                res = api(token, "sendMessage", {"chat_id": chat_id, "text": "\n".join(lines)})
                sent[date] = (res or {}).get("result", {}).get("message_id")
                state["digestSent"] = sent
                write_json_atomic(STATE_PATH, state)
                print(json.dumps({"ok": True, "digest": True, "date": date,
                                  "count": len(today_rows), "messageId": sent[date]}, ensure_ascii=False))
                return 0
            except Exception as e:
                print(json.dumps({"ok": False, "digest": True, "date": date, "error": type(e).__name__},
                                 ensure_ascii=False))
                return 1
        print(json.dumps({"ok": True, "digest": True, "date": date, "count": len(today_rows),
                          "skipped": "already-sent" if date in sent else "nothing-posted"},
                         ensure_ascii=False))
        return 0

    if not token and not args.dry_run:
        print(json.dumps({"ok": False, "error": "missing TG_BOT_TOKEN"}, ensure_ascii=False))
        return 1

    pool_doc = read_json(POOL_PATH, None)
    if not pool_doc:
        print(json.dumps({"ok": False, "error": "missing pool.json"}, ensure_ascii=False))
        return 1
    items = pool_doc.get("items") or []

    if not token and not args.dry_run:
        print(json.dumps({"ok": False, "error": "missing TG_BOT_TOKEN"}, ensure_ascii=False))
        return 1

    pool_doc = read_json(POOL_PATH, None)
    if not pool_doc:
        print(json.dumps({"ok": False, "error": "missing pool.json"}, ensure_ascii=False))
        return 1
    items = pool_doc.get("items") or []

    state = read_json(STATE_PATH, None) or {"version": 1, "posted": []}
    posted = state.get("posted") or []

    # 已占位或未确认的 url 一律视为「不要再发」（宁可漏发，也不要在频道里出重复帖）
    blocked_urls = {str(p.get("url") or "").strip() for p in posted if p.get("url")}
    posted_today = [p for p in posted if str(p.get("at") or "").startswith(date)]

    # 候选：链接合规 + 封面确实是本地文件 + 没发过
    candidates = []
    for it in items:
        url = str(it.get("url") or "").strip()
        if not KUAKE_RE.match(url):
            continue
        cover = str(it.get("cover") or "").strip()
        cover_abs = cover if os.path.isabs(cover) else os.path.join(COVER_ROOT, cover.replace("/", os.sep))
        if not cover or not os.path.isfile(cover_abs):
            continue
        if url in blocked_urls:
            continue
        candidates.append(dict(it, _cover_abs=cover_abs))

    in_window = WINDOW_START_H <= hour <= WINDOW_END_H
    window_len = WINDOW_END_H - WINDOW_START_H
    elapsed = max(0.0, hour - WINDOW_START_H)
    expected = (min(DAILY_TARGET, int(DAILY_TARGET * elapsed / window_len))
                if in_window else (0 if hour < WINDOW_START_H else DAILY_TARGET))

    slots_left = max(1, int((WINDOW_END_H - hour) * SLOTS_PER_HOUR))
    backlog = len(candidates) > slots_left
    gap_lo, gap_hi = GAP_JITTER_BACKLOG if backlog else GAP_JITTER
    min_gap = gap_lo + random.randint(0, gap_hi - gap_lo)

    manual = args.next
    need = max(0, expected - len(posted_today))
    if in_window and candidates:
        need = max(need, 1)
    need = min(need, MAX_PER_RUN, len(candidates))
    if not in_window and not manual:
        need = 0
    if manual:
        need = min(1, len(candidates))

    last_at = 0
    for p in posted:
        try:
            ts = datetime.fromisoformat(str(p.get("at")).replace("Z", "+00:00"))
            last_at = max(last_at, ts.timestamp())
        except Exception:
            pass
    gap_min = (now.timestamp() - last_at) / 60.0 if last_at else 999.0
    gap_blocked = (not manual) and gap_min < min_gap
    if gap_blocked:
        need = 0

    random.shuffle(candidates)
    picks = candidates[:need]
    plan = {
        "ok": True, "date": date, "localTime": local.strftime("%H:%M"),
        "inWindow": in_window, "expected": expected,
        "postedToday": len(posted_today), "remaining": len(candidates), "backlog": backlog,
        "minGap": min_gap, "lastPostMinAgo": None if not last_at else round(gap_min),
        "gapBlocked": gap_blocked, "toPostNow": len(picks),
    }

    if args.dry_run or not picks:
        plan["toPost"] = [{"title": p.get("title"), "url": p.get("url")} for p in picks]
        plan["dryRun"] = args.dry_run
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    # 发帖前的随机停顿（像真人，不踩整刻）
    delay = random.randint(0, PRE_POST_DELAY_MAX_S)
    if delay:
        time.sleep(delay)

    # 先占位再发：进程若在「已发出、还没记账」之间被杀，下一轮也不会重发
    item = picks[0]
    in_flight_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec = {"id": item.get("id"), "title": item.get("title"), "url": item.get("url"),
           "at": in_flight_at, "status": "in_flight", "message_id": None, "imageOk": None}
    posted.append(rec)
    state["posted"] = posted
    write_json_atomic(STATE_PATH, state)

    caption = build_caption(item.get("text"), channel_link)
    result, image_ok, warning = None, None, None
    try:
        result = api(token, "sendPhoto",
                     {"chat_id": chat_id, "caption": caption,
                      "reply_markup": build_markup(item.get("url"), channel_link)},
                     files=[("photo", item["_cover_abs"], mime_of(item["_cover_abs"]))])
        image_ok = True
    except urllib.error.HTTPError as err:
        detail = ""
        try:
            detail = err.read().decode("utf-8", "ignore")[:300]
        except Exception:
            pass
        if err.code == 400:
            # 明确被拒（通常是按钮/markup 或图片问题）→ 只保留订阅按钮重试一次
            try:
                result = api(token, "sendPhoto",
                             {"chat_id": chat_id, "caption": caption,
                              "reply_markup": json.dumps(
                                  {"inline_keyboard": [[{"text": "📢 订阅频道 · 每天更新",
                                                         "url": channel_link}]]},
                                  ensure_ascii=False)},
                             files=[("photo", item["_cover_abs"], mime_of(item["_cover_abs"]))])
                image_ok = True
                warning = "markup_fallback"
            except urllib.error.HTTPError as err2:
                # 封面确实发不出去 → 退纯文字（并如实标注）
                try:
                    result = api(token, "sendMessage",
                                 {"chat_id": chat_id, "text": caption,
                                  "reply_markup": build_markup(item.get("url"), channel_link)})
                    image_ok = False
                    warning = "image_failed:%s" % err2.code
                except Exception as err3:
                    posted.pop()  # HTTP 明确报错 = 肯定没发出去，撤掉占位，下一轮可重试
                    write_json_atomic(STATE_PATH, state)
                    print(json.dumps({**plan, "ok": False, "error": "send_failed", "detail": detail},
                                     ensure_ascii=False))
                    return 1
        else:
            posted.pop()  # 明确被拒（401/403/404 等）= 没发出去，撤掉占位
            write_json_atomic(STATE_PATH, state)
            print(json.dumps({**plan, "ok": False, "error": "http_%s" % err.code, "detail": detail},
                             ensure_ascii=False))
            return 1
    except Exception as err:
        # 超时/网络异常：**不重试**。第一次可能已经发出去了，重发会出现重复帖。
        rec.update(status="uncertain", uncertain=True, reason=type(err).__name__,
                   instruction="Do not resend automatically; check the channel first.")
        write_json_atomic(STATE_PATH, state)
        print(json.dumps({**plan, "ok": False, "error": "uncertain", "reason": type(err).__name__},
                         ensure_ascii=False))
        return 1

    msg = (result or {}).get("result") or {}
    rec.update(status="confirmed", confirmed=True, message_id=msg.get("message_id"),
               imageOk=image_ok, imageWarning=warning,
               hasButton=bool(msg.get("reply_markup")))
    write_json_atomic(STATE_PATH, state)
    print(json.dumps({**plan, "ok": True, "sent": {
        "title": item.get("title"), "url": item.get("url"),
        "messageId": rec["message_id"], "imageOk": image_ok,
        "imageWarning": warning, "prePostDelaySec": delay}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())