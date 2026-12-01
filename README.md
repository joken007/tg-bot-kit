# tg-bot-kit —— Telegram 频道自动发帖（不用开电脑）

`@kuake0007`（夸克网盘资源分享）的**云端**发帖机器人。

和本机那套（`E:\deepseek\workbench-data\ops.cmd tgpost`）**同口径**：
只发网盘资源、每条必须带封面、单轮 1 条、时间窗 07:00–23:00（北京时间）、
间隔随机 12–26 分钟（积压 8–15 分钟）、每天最低 10 条不设上限。

区别只在「谁按按钮」：本机那套要 DSH + Windows 开着；这套跑在 GitHub Actions 上，
你的电脑关机、断电、断网都不影响它 07:00–23:00 每 15 分钟醒来一次。

---

## 文件

| 文件 | 作用 |
|---|---|
| `tick.py` | 发帖本体。单文件，只用 Python 标准库，**零依赖** |
| `pool.json` | 资源池（标题 / 分类 / 链接 / 文案 / 封面）。已剔除本机台账里发过的 |
| `covers/` | 资源池里用到的封面（发送时以 `sendPhoto` 上传） |
| `state.json` | 云端台账（发了哪条、message_id、imageOk）。每次跑完提交回仓库 |
| `build_pool.py` | **只在本机跑**：重新生成 `pool.json` + `covers/`（见下） |
| `tests/fake_tg.py` | 假 Bot API，本机自测用（不占真频道） |

## 部署（一次性，3 分钟）

```bash
# 1. 建仓库（gh 已登录即可）
gh repo create tg-bot-kit --private --source=. --push

# 2. 配 bot token（只能从本机配置文件读出来，永不写进仓库）
gh secret set TG_BOT_TOKEN < /tmp/token.txt    # 临时文件用下面命令生成

gh workflow enable tg-post
```

从本机 `tg-config.json` 取 token（不打印到聊天里）：

```powershell
python -c "import json;print(json.load(open(r'E:\deepseek\workbench-data\tg-config.json',encoding='utf-8-sig'))['bot_token'])" > $env:TEMP\token.txt
```

> **仓库要 private**：`state.json` 里有全部已发资源标题与链接，公开了等于把目录送人。
> GH private 仓库每月 2000 分钟 Actions，这套单次约 40 秒、每天 64 次，够用仍有富余。
> public 仓库无限分钟，代价是全量公开。

## 日常几乎不用管

- 每天 07:00–23:00 每 15 分钟一档，`state.json` 自动提交回仓库
- 想看记录：`gh run list --workflow tg-post.yml`
- 想手动发一条：`gh workflow run tg-post.yml` 或把 `--next` 加进 workflow_dispatch 参数

## 资源池会用完，要补

池子 281 条、每天 30 条左右 ≈ **9 天**。用完后 Actions 会一切正常但一条也不发。
补法（**只能在本机跑**，因为封面在本机）：

```powershell
cd E:\deepseek\workbench-data\tg-bot-kit
D:\...\python.exe build_pool.py --days 0 --limit 600
git add pool.json covers
git commit -m "pool: 补充资源池"
git push
```

`build_pool.py` 自动做三件事：合并所有历史发布包 → 剔除本机台账已发的 → 封面压缩转 JPEG。

## 故障自检

| 症状 | 处理 |
|---|---|
| log 里 `missing TG_BOT_TOKEN` | secret 没配：`gh secret set TG_BOT_TOKEN` |
| log 里 `http_401` | token 被 @BotFather 重置了，本机 `tg-config.json` 重取 |
| log 里 `uncertain` / `http_5xx` | 网络或上游抖动；**不要**重跑（可能已发出去了，重跑=重复帖） |
| 频道里没新帖 | ① `gh run list` 看 workflow 是否 enabled；② `gh run view --log`；③ 用 dry-run 看 `remaining` 是不是 0（池空了） |
| 频道里重复帖 | 只在「Actions 和本机 DSH 同时在跑」时发生 → 停掉本机 `tgpost` 档位 |

## 本机自测（不碰真频道）

```powershell
$env:TG_API_BASE="http://127.0.0.1:18081"; $env:TG_BOT_TOKEN="test"
python .\tests\fake_tg.py --port 18081   # 另开一个终端
python tick.py --dry-run                # 这个项目里
copy tick.py $env:TEMP\tgtest ; python $env:TEMP\tgtest\tick.py --next
```