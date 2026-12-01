#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_pool.py —— 在本地把「可发资源池」打包成线上 bot 能直接吃的 pool.json + covers/

用途：把最近 N 天的 publish-packs/*/pack-tg.json 合并去重，抽成一份自包含资源池
（标题 / 分类 / 夸克链接 / 文案 / 封面本地相对路径），并把用到的封面复制进 kit/covers/。

跑法（本机）：
    python build_pool.py --days 30 --limit 200

产出：
    pool.json            # tick.py 的唯一数据源
    covers/*.png         # 封面（相对 pool.json 里的 cover 字段）
"""
import argparse
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PACKS = os.path.abspath(os.path.join(HERE, "..", "publish-packs"))
JPEG_THRESHOLD = 120 * 1024      # 超过这个体积的封面转 JPEG，仓库小、Actions checkout 快
JPEG_QUALITY = 85
MAX_SIDE = 1600                  # 长边上限，Telegram 传输足够


def fit_cover(src, dst):
    """把封面压缩到合理体积/尺寸；返回 True 表示做了一次重编码。依赖 PIL（缺失则原样复制）。"""
    try:
        from PIL import Image
    except Exception:
        shutil.copyfile(src, dst)
        return False
    try:
        with Image.open(src) as im:
            w, h = im.size
            if max(w, h) > MAX_SIDE:
                scale = MAX_SIDE / float(max(w, h))
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            if os.path.exists(dst):
                os.remove(dst)
            im.convert("RGB").save(dst, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
            return os.path.getsize(dst) < os.path.getsize(src)
    except Exception:
        if os.path.exists(dst):
            os.remove(dst)
        shutil.copyfile(src, dst)
        return False


def cover_ext(src):
    """封面要用什么扩展名：会被重编码成 .jpg，否则用原扩展名。"""
    try:
        return ".jpg" if os.path.getsize(src) >= JPEG_THRESHOLD else (os.path.splitext(src)[1].lower() or ".png")
    except OSError:
        return ".png"


def load_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def text_of(item):
    c = item.get("copy") or {}
    for key in ("group", "moments", "x"):
        s = str(c.get(key) or "").replace("\r", "").strip()
        if s:
            # 去掉末尾话题标签（TG 上没用，还会挤占 caption 预算）
            s = re.sub(r"(?:^|\s)((?:#[^\s#]+)(?:\s+#[^\s#]+)*)\s*$", "", s).strip()
            return s
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30, help="回看最近多少天的发布包；0 = 全部")
    ap.add_argument("--limit", type=int, default=200, help="资源池上限（按天新→旧取）")
    ap.add_argument("--out", default=os.path.join(HERE, "pool.json"))
    ap.add_argument("--exclude-ledger", action="store_true", default=True,
                    help="剔除已在本机 TG 台账里发过的资源（默认开，防止云端重复发）")
    args = ap.parse_args()

    # 已发过的 url：从 publish-packs/*/tg-posted.json 汇总（任何状态都算发过，宁可少发）
    already = set()
    if args.exclude_ledger:
        for day in os.listdir(PACKS):
            led_path = os.path.join(PACKS, day, "tg-posted.json")
            if not os.path.isfile(led_path):
                continue
            try:
                led = load_json(led_path)
            except Exception:
                continue
            for p in led.get("items") or []:
                u = str(p.get("url") or "").strip()
                if u:
                    already.add(u)

    cover_dir = os.path.join(HERE, "covers")
    os.makedirs(cover_dir, exist_ok=True)

    all_days = sorted([d for d in os.listdir(PACKS) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)],
                      reverse=True)
    days = all_days if args.days == 0 else all_days[: args.days]

    seen = set()
    pool = []
    stats = {"packs": 0, "raw": 0, "dup": 0, "no_cover": 0, "no_text": 0, "already": 0,
             "alreadyPosted": len(already)}

    for day in days:  # 新 → 旧
        # 每天的发布包有 3 份（pack-tg / pack-x / pack），条目带 cover 本地路径；全都要，
        # 因为 pack-tg 只有当天挑中的 40 条，另外两份覆盖更多历史条目。
        pack_paths = [os.path.join(PACKS, day, n) for n in ("pack-tg.json", "pack-x.json", "pack.json")]
        packs_read = 0
        for pack_path in pack_paths:
            if not os.path.isfile(pack_path):
                continue
            stats["packs"] += 1
            try:
                pack = load_json(pack_path)
            except Exception as e:
                print(f"[warn] 读不了 {pack_path}: {e}", file=sys.stderr)
                continue
            for it in pack.get("items") or []:
                stats["raw"] += 1
                url = str(it.get("url") or "").strip()
                cover = str(it.get("cover") or "").strip()
                if not re.fullmatch(r"https://pan\.quark\.cn/s/[0-9a-z]{6,}", url, re.I):
                    continue
                if url in seen:
                    stats["dup"] += 1
                    continue
                if url in already:
                    stats["already"] += 1
                    continue
                if not cover or not os.path.isfile(cover):
                    stats["no_cover"] += 1
                    continue
                text = text_of(it)
                if not text:
                    stats["no_text"] += 1
                    continue
                seen.add(url)
                name = "c%03d%s" % (len(pool) + 1, cover_ext(cover))
                fit_cover(cover, os.path.join(cover_dir, name))
                pool.append({
                    "id": len(pool) + 1,
                    "title": it.get("title") or "",
                    "category": it.get("category") or "",
                    "url": url,
                    "text": text,
                    "cover": "covers/" + name,
                "from": day,
            })
            if len(pool) >= args.limit:
                break
        if len(pool) >= args.limit:
            break
    pool = pool[: args.limit]

    out = {"version": 1, "builtAt": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
           "items": pool}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    # 顺手把本机台账「播种」成云端台账：cloud state.json 里已有这些 url，
    # 才不会把本机发过的资源又发一遍。本机重跑都是幂等覆盖。
    state_doc = {"version": 1, "posted": []}
    for day in all_days:
        led_path = os.path.join(PACKS, day, "tg-posted.json")
        if not os.path.isfile(led_path):
            continue
        try:
            led = load_json(led_path)
        except Exception:
            continue
        for p in led.get("items") or []:
            u = str(p.get("url") or "").strip()
            if not u:
                continue
            state_doc["posted"].append({
                "id": p.get("index"), "title": p.get("title"), "url": u,
                "at": p.get("at"), "status": p.get("status"),
                "message_id": p.get("message_id"), "imageOk": p.get("imageOk"),
            })
    state_path = os.path.join(HERE, "state.json")
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state_doc, f, ensure_ascii=False, indent=1)

    print(json.dumps({"ok": True, "out": args.out, "pool": len(pool),
                      "state": state_path, "seededPosted": len(state_doc["posted"]),
                      **stats}, ensure_ascii=False))


if __name__ == "__main__":
    main()
