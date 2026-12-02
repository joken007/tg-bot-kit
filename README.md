# tg-bot-kit —— Telegram 频道自动发帖（不用开电脑）

`@kuake0007`（夸克网盘资源分享）的**云端**发帖机器人。

和本机那套（`E:\deepseek\workbench-data\ops.cmd tgpost`）**同口径**：
只发网盘资源、每条必须带封面、单轮 1 条、时间窗 07:00–23:00（北京时间）、
间隔随机 12–26 分钟（积压 8–15 分钟）、每天最低 10 条不设上限。

---

## ⚠️ 触发机制（2026-12-02 定稿，别再走弯路）

**这个账号下 GitHub 的 `schedule`(cron) 整体不工作**：公有仓库、私有仓库都试过，
多个 cron 表达式、20+ 小时，`actions/runs` 里**零条 `event=schedule`**；
`state=active`、`default_branch=main`、`allowed_actions=all` 全部正常。
`workflow_run` 链式触发只能走一层（A→B 成功，B→A 被 GitHub 禁止）。

**最终方案：deploy key 推心跳 → `push` 事件自续。**

```
telegram-post 跑完 → 用 deploy key 推 .chain/heartbeat.txt → push 事件 → 下一次 telegram-post
```

deploy key 是仓库级、仅此仓库可写，权限面比 PAT 小得多（私钥只在 Actions secret 里）。
为什么不能是 GITHUB_TOKEN：GITHUB_TOKEN 发起的 push **不触发** workflow，链会断。

**两条互为备份的 re-arm 通路**：
1. 主路：`telegram-post` 每跑自己推一次心跳
2. 备用路：`chain-tick` 由 telegram-post 的完成事件触发，只在「上次心跳 > 35 分钟」时才推心跳拉活
   ——正常情况它什么都不做、直接退出，所以不会越跑越多

**今晚（2026-12-02 23:00）之前修掉的一个致命 bug**：原 `timeout-minutes: 45`，
而半夜「窗口外睡 90 分钟」会把 job 拖到超时被杀 → 心跳推不出去 → 整条链在每晚 23:00 断掉。
现在 `timeout-minutes: 120`，最长睡眠 75 分钟，留足余量。

节拍：窗口内每 24 分钟一拍；UTC 15:00–15:40（北京 23:00–23:40）加密到 5 分钟一档，
保证「今日速览」必有一次命中；其余窗口外时间 75 分钟一拍，只推心跳不发帖。

## 你不用盯它

- 电脑开着、关着、断网都一样跑（全程在 GitHub Actions 上）
- 心跳推送失败重试 6 次 + 校验收尾，还失败则 run 判失败 → **GitHub 自动给你发邮件**
- 真断了也只有两种原因：GitHub 侧抽风，或 deploy key 失效。重新推一次就活：
  `gh workflow run telegram-post.yml`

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