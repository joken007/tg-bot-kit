# tg-bot-kit —— Telegram 频道自动发帖（不用开电脑）

`@kuake0007`（夸克网盘资源分享）的**云端**发帖机器人。

和本机那套（`E:\deepseek\workbench-data\ops.cmd tgpost`）**同口径**：
只发网盘资源、每条必须带封面、单轮 1 条、时间窗 07:00–23:00（北京时间）、
间隔随机 12–26 分钟（积压 8–15 分钟）、每天最低 10 条不设上限。

---

## ⚠️ 触发机制（2026-12-02 实测结论，别再走弯路）

**这个账号下 GitHub 的 `schedule`(cron) 触发器完全不工作。**
证据：两个仓库（本仓库 + quark-pan-resources）、多个 cron 表达式、20+ 小时，
`actions/runs` 里**零条 `event=schedule`**；而 `state=active`、`default_branch=main`、
`allowed_actions=all` 全部正常，手动 `workflow_dispatch` 也正常。

**`workflow_run` 链式触发只能走一层**：`telegram-post` 跑完能唤醒 `chain-tick`，
但 `chain-tick` 跑完再也唤不醒 `telegram-post`（GitHub 防循环）。

**所以最终用的是 `push` 自续链**：
每次运行末尾用 **deploy key**（不是 GITHUB_TOKEN —— 后者推的 push 不触发 workflow）
推一个心跳文件 `.chain/heartbeat.txt` → 这个 push 触发下一次运行 → 循环。
deploy key 是仓库级、仅此仓库可写，权限面比 PAT 小得多。

节拍：窗口内每跑**睡 24 分钟**再发（≈2.3 条/小时 ≈ 37 条/天）；
窗口外睡 90 分钟只推心跳，保证早上 07:00 能自己醒。

## 文件

| 文件 | 作用 |
|---|---|
| `tick.py` | 发帖本体。单文件、只用标准库、**零依赖** |
| `pool.json` | 资源池（标题/分类/链接/文案/封面） |
| `covers/` | 封面图（`sendPhoto` 上传） |
| `state.json` | 云端台账（发了哪条、message_id、imageOk），每跑提交回仓库 |
| `sync_pool_from_web.py` | **本机跑**：从网页资源库增量扩容资源池 |
| `build_pool.py` | **本机跑**：从历史发布包重建整个池子 |
| `tests/fake_tg.py` | 假 Bot API，本机自测不占真频道 |

## 补池（池子会用完）

池子 360+ 条，按 30–40 条/天 ≈ 9–12 天。补池（本机，几秒钟，幂等）：

```powershell
cd E:\deepseek\workbench-data\tg-bot-kit
C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe sync_pool_from_web.py --push
```

它读 GitHub Pages 上的 `data.json`（入库链路每小时自动推），剔除非资源/风险/已发的，
封面从 `quark-covers/<sha1>.png` 取，压缩后进 `covers/`。

> 封面真正的大本营是 `E:\deepseek\workbench-data\quark-covers\<itemId>.png`
> （`gen-quark-covers2.mjs` 写，按 `sha1(date|title)` 命名）。
> `publish-packs/*/covers` 只是发布包选中哪条就复制哪条，**不是全集**。

## 日常运维

```powershell
gh run list --limit 5                 # 看链有没有在跑
gh run list --limit 1 --json event    # 应该是 push（自续链）或 workflow_dispatch
gh workflow run telegram-post.yml -f next=true   # 立刻补发一条
gh workflow run telegram-post.yml -f dry_run=true # 只看计划不发
```

**链断了怎么救**：随便推一次带 `.chain/` 的提交，或 `gh workflow run telegram-post.yml`。
判断依据：`gh run list` 最近一条超过 30 分钟还没新的 → 链停了。

## 故障对照

| 症状 | 处理 |
|---|---|
| `missing TG_BOT_TOKEN` | `gh secret set TG_BOT_TOKEN` |
| `http_401` | token 被 @BotFather 重置，从本机 `tg-config.json` 重取 |
| `uncertain` / `http_5xx` | 网络抖动；**不要重跑**（可能已发出，重跑=重复帖） |
| 心跳步骤报 `Permission denied (publickey)` | deploy key 失效：重新生成并 `gh api .../keys` 添加、更新 `CHAIN_DEPLOY_KEY` |
| `remaining` 变 0 | 池子空了，跑上面的补池命令 |
| 频道里重复帖 | 只在「Actions 和本机 DSH 同时在跑」时发生；本机档位已暂停 |