#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_pool_from_web.py —— 从「网页资源库」给云端发帖池扩容。

背景：
  本机入库链路（ops.cmd quark）每小时会把成果推到 GitHub Pages：
  https://joken007.github.io/quark-pan-resources/data.json
  这个文件公开可读、持续增长，是比 publish-packs 更大的资源源。

  但它只有 t/s/p/u/d 五个字段，**没有封面也没有文案**——封面只存在于本机
  publish-packs/*/covers。而 TG 强约束是「每条必须带配图发布」。
  所以本脚本做三件事：
    1. 读网页库，剔除非资源/风险条目/已发过的
    2. 只收「本机确实有封面文件」的那些，封面压缩后进 covers/
    3. 文案按 quark-publish-pack.py 的同款兜底模板生成（标题 + 文件数 + 链接）
  没封面的条目不硬发，写进 no-cover-report.json 等以后补图。

跑法（本机，几秒钟）：
    python sync_pool_from_web.py             # 只写文件
    python sync_pool_from_web.py --push      # 写完顺手 git commit + push 到 tg-bot-kit

产出：
    pool.json            追加条目（id 与封面名都续号，不重写已有）
    covers/*.jpg|png     新增封面
    no-cover-report.json 缺封面、暂时发不了的清单
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.abspath(os.path.join(HERE, ".."))
WEB_DATA = os.path.join(BASE, "promo", "netpan-web", "data.json")
LEDGER = os.path.join(r"E:\workbuddy", ".huncun", "夸克+飞书", "data", "ledger.jsonl")
PACKS_ROOT = os.path.join(BASE, "publish-packs")
STATE_PATH = os.path.join(HERE, "state.json")
POOL_PATH = os.path.join(HERE, "pool.json")

KUAKE_RE = re.compile(r"^https://pan\.quark\.cn/s/[0-9a-z]{6,}$", re.I)

# 与 quark-publish-pack.py 的 is_risky 同口径（那三类精准信号）。
# 这里只做「新增条目」过滤，不动已入库内容，也不算改链路。
RISK_CATEGORIES = {"知识付费", "网文专区", "安卓TV影视软件专区"}
RISK_BRAND = re.compile(
    r"学为贵|新东方|新航道|沪江|考虫|雅思哥|王陆|钟培文|刘洪波|唐迟|徐涛|"
    r"腿姐|肖秀荣|张宇|李永乐|王道论坛|西综|田静|丹丹|米鹏|唐静|陆寓丰|"
    r"万门大学|多邻国|得到|樊登|喜马拉雅|荔枝微课|千聊|混沌|得到高研|"
    r"刘澜|六叔|叔贵|瞿炜|蔡汶川|卢菁|赛普|张泉灵|林超|"
    r"WorkBuddy|筑基|弟子班|密训|私塾|打卡营|陪跑")
RISK_SELL = re.compile(
    r"付费订阅|付费观看|付费课程|付费专栏|付费社群|付费进群|付费群|"
    r"低价出|低价转让|低价出课|一手资源|付费版|破解版|盗版|绿色破解|"
    r"永久不过期|包更新|内部渠道|一手货源|代理分销")


def risky(title, category):
    if (category or "").strip() in RISK_CATEGORIES:
        return True
    blob = f"{title or ''} {category or ''}"
    return bool(RISK_BRAND.search(blob) or RISK_SELL.search(blob))


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, doc):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ── 封面处理（与 build_pool.py 同一套：超阈值转 JPEG 控体积） ────────────────
JPEG_THRESHOLD = 120 * 1024
MAX_SIDE = 1600


def fit_cover(src, dst):
    ext = os.path.splitext(dst)[1].lower()
    try:
        from PIL import Image
    except Exception:
        import shutil
        shutil.copyfile(src, dst)
        return
    try:
        with Image.open(src) as im:
            w, h = im.size
            if max(w, h) > MAX_SIDE:
                scale = MAX_SIDE / float(max(w, h))
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            if ext in (".jpg", ".jpeg"):
                im.convert("RGB").save(dst, "JPEG", quality=85, optimize=True, progressive=True)
            else:
                im.save(dst)
    except Exception:
        import shutil
        shutil.copyfile(src, dst)


def cover_of(src):
    """封面要用什么扩展名：会被重编码成 .jpg，否则用原扩展名。"""
    try:
        if os.path.getsize(src) >= JPEG_THRESHOLD:
            return ".jpg"
        return os.path.splitext(src)[1].lower() or ".png"
    except OSError:
        return ".png"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true", help="写完顺手提交并推到 tg-bot-kit")
    ap.add_argument("--limit", type=int, default=500, help="本轮最多收多少条")
    args = ap.parse_args()

    web = load_json(WEB_DATA, None)
    if not web:
        print(json.dumps({"ok": False, "error": "读不到网页库 data.json，先跑入库/netpan-web-sync"},
                         ensure_ascii=False))
        return 1
    web_items = web.get("items") or []

    # 封面索引。
    # ⚠️ 2026-12-01 教训：一开始只扫 publish-packs/*/covers，判断「161 条里 80 条无封面」——
    # 那是错的。封面真正的大本营是 quark-covers/<itemId>.png（gen-quark-covers2.mjs 写），
    # 按 sha1(date|title) 命名；publish-packs 只是发布包选中哪些就复制哪些。
    # 所以顺序：① ledger itemId → quark-covers  ② quark-covers.json 登记的 file  ③ 发布包副本
    import hashlib
    ledger_by_url = {}
    try:
        with open(LEDGER, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                u = (r.get("url") or "").strip()
                if u:
                    ledger_by_url[u] = r
    except FileNotFoundError:
        pass

    def item_id(r):
        key = "%s|%s" % (r.get("date") or "", r.get("title") or "")
        return "q-" + hashlib.sha1(key.encode()).hexdigest()[:12]

    QC_DIR = os.path.join(BASE, "quark-covers")
    QC_META = os.path.join(BASE, "quark-covers.json")
    qc_meta = load_json(QC_META, {})

    url2cover = {}
    # ① ledger 行 → quark-covers/<id>.png（最主要的来源）
    for u, r in ledger_by_url.items():
        p = os.path.join(QC_DIR, "%s.png" % item_id(r))
        if os.path.isfile(p) and os.path.getsize(p) > 1000:
            url2cover.setdefault(u, p)
    # ② quark-covers.json 里登记的 file（补 ① 漏掉的，比如标题被改过名的）
    for _k, v in qc_meta.items():
        if not isinstance(v, dict):
            continue
        fp = (v.get("file") or "").strip()
        title = (v.get("title") or "").strip()
        if fp and title and os.path.isfile(fp):
            for u, r in ledger_by_url.items():
                if (r.get("title") or "").strip() == title:
                    url2cover.setdefault(u, fp)
    # ③ 发布包里复制过的副本
    for pk in (glob.glob(os.path.join(PACKS_ROOT, "*", "pack.json"))
               + glob.glob(os.path.join(PACKS_ROOT, "*", "pack-tg.json"))
               + glob.glob(os.path.join(PACKS_ROOT, "*", "pack-x.json"))):
        try:
            pack = load_json(pk, {})
        except Exception:
            continue
        for it in pack.get("items") or []:
            u = (it.get("url") or "").strip()
            c = (it.get("cover") or "").strip()
            if u and c and os.path.isfile(c):
                url2cover.setdefault(u, c)

    # 已发过：本机 TG 台账 + 云端台账 + 现有池子，三处都算
    blocked = set()
    for lp in glob.glob(os.path.join(PACKS_ROOT, "*", "tg-posted.json")):
        try:
            led = load_json(lp, {})
        except Exception:
            continue
        for p in led.get("items") or []:
            u = (p.get("url") or "").strip()
            if u:
                blocked.add(u)
    st = load_json(STATE_PATH, {"posted": []})
    for p in st.get("posted") or []:
        u = (p.get("url") or "").strip()
        if u:
            blocked.add(u)
    pool = load_json(POOL_PATH, {"items": []})
    for p in pool.get("items") or []:
        u = (p.get("url") or "").strip()
        if u:
            blocked.add(u)

    next_id = max([p.get("id") or 0 for p in pool.get("items") or []] or [0]) + 1

    # ledger：拿 files 数，用来生成「共 N 个文件」这句自然文案
    # （url -> ledger 行已在上面建好，这里直接用）

    added, skipped_no_cover, skipped_risky, skipped_seen = [], [], 0, 0
    cover_dir = os.path.join(HERE, "covers")
    os.makedirs(cover_dir, exist_ok=True)

    for it in web_items:
        if len(added) >= args.limit:
            break
        url = (it.get("u") or "").strip()
        title = (it.get("t") or "").strip()
        cat = (it.get("p") or "").strip()
        if not KUAKE_RE.match(url) or not title:
            continue
        if url in blocked:
            skipped_seen += 1
            continue
        if risky(title, cat):
            skipped_risky += 1
            continue
        cover = url2cover.get(url)
        if not cover:
            skipped_no_cover.append({"title": title, "category": cat, "url": url,
                                     "date": it.get("d")})
            continue
        files = ledger_by_url.get(url, {}).get("files")
        lines = [title]
        if isinstance(files, int) and files > 1:
            lines.append("已按目录整理好，共 %d 个文件" % files)
        elif cat:
            lines.append("%s 方向的成套资料" % cat)
        lines.append("链接：%s" % url)
        lines.append("需要的自取，失效喊我补")
        text = "\n".join(lines)

        name = "c%03d%s" % (next_id, cover_of(cover))
        fit_cover(cover, os.path.join(cover_dir, name))
        pool.setdefault("items", []).append({
            "id": next_id, "title": title, "category": cat, "url": url,
            "text": text, "cover": "covers/" + name,
            "from": "web:%s" % (it.get("d") or "?"),
        })
        blocked.add(url)
        added.append({"id": next_id, "title": title, "url": url})
        next_id += 1

    pool["version"] = 1
    pool["lastSyncFromWeb"] = datetime.now().isoformat(timespec="seconds")
    write_json(POOL_PATH, pool)
    write_json(os.path.join(HERE, "no-cover-report.json"),
                {"updated": datetime.now().isoformat(timespec="seconds"),
                 "missing": skipped_no_cover})

    out = {"ok": True, "webItems": len(web_items), "added": len(added),
           "poolTotal": len(pool.get("items") or []),
           "skippedSeen": skipped_seen, "skippedRisky": skipped_risky,
           "skippedNoCover": len(skipped_no_cover)}
    print(json.dumps(out, ensure_ascii=False))

    if args.push and added:
        cmds = [["git", "add", "pool.json", "covers", "no-cover-report.json"],
                ["git", "-c", "user.name=tg-bot", "-c", "user.email=tg-bot@users.noreply.github.com",
                 "commit", "-m", "pool: 从网页库扩容 +%d 条（无封面 %d 条待补图）" % (len(added), len(skipped_no_cover))]]
        for c in cmds:
            r = subprocess.run(c, cwd=HERE, capture_output=True, text=True)
            if "nothing to commit" in (r.stdout + r.stderr):
                print(json.dumps({"ok": True, "push": "nothing-to-commit"}, ensure_ascii=False))
                break
            if r.returncode != 0:
                print(json.dumps({"ok": False, "step": c[1], "err": (r.stderr or "")[:200]},
                                 ensure_ascii=False))
                return 1
        pr = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=HERE,
                            capture_output=True, text=True)
        print(json.dumps({"ok": pr.returncode == 0, "push": "done" if pr.returncode == 0
                          else (pr.stderr or "")[:300]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())