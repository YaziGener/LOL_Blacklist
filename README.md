# LOL 黑名单助手

**个人 Web 版**已增加独立的网页服务、移动端界面和 Windows 采集端。请先看[本地演示与数据迁移](docs/网页版.md)、[采集端说明](collector/README.md)和[独立部署说明](deploy/README.md)。新采集端会把对局与命中记录同步到你配对的服务，旧版仍按原来的方式运行。

## 原有 Windows 本地版

以下说明仅适用于原来的 `main.py` 和本地控制台。

把坑过你的队友记进**本机黑名单**，进游戏前就知道谁在你的名单里。全程只读英雄联盟客户端自带的本地 API（LCU）——不注入、不改内存、不代操作。

**English** — A local, read-only League of Legends assistant (Chinese server). It reads the client's own local API (LCU) to check whether your teammates are on your personal blacklist during champion select, lets you blacklist all ten players with one click after a game, and keeps the last 200 matches on disk. No injection, no memory reading, no automation, no network — your data never leaves the machine.

![选人检测与结算](docs/screenshot-champ-select.png)

---

## 它做什么

| 场景 | 你会看到 |
|---|---|
| **进选人** | 「本局队友检查」逐位列出队友——命中黑名单的标红并显示原因与命中次数，安全的标绿；整张卡按结果变红或变绿 |
| **对局结束** | 「本局结算」列出 10 人，已拉黑的标灰，其余一键拉黑（可选预设原因或自己写） |
| **翻旧账** | 「对局历史」留存最近 200 局，可按玩家搜索、看「相遇 ×N」、直接从历史里拉黑；**程序没开时打的局会自动补录**（也可点「补全历史」手动补） |
| **批量录入** | 粘贴多行 ID，或**直接拖入 / 选择 TXT 文件**批量拉黑（自动识别 UTF-8 与 GBK，国服记事本导出的都能读） |
| **数据放哪** | 顶栏「⚙ 设置」查看／更换存储目录（可选迁移现有数据），不用改代码也不用重启 |

结算页长这样（10 人名单 + 已拉黑标记 + 一键拉黑）：

![结算一键拉黑](docs/screenshot-one-click-blacklist.png)

## 它不做什么

把边界写清楚，比事后解释有用：

- ❌ 不读游戏进程内存、不注入、不 HOOK、不改客户端 UI
- ❌ 不模拟键鼠、不自动 Accept、不秒退、不代你操作任何东西
- ❌ 不联网、不上传、不需要登录任何账号——黑名单就是本机一个 JSON 文件
- ✅ 发现黑名单队友**只提醒**，是否继续由你自己决定
- ✅ 技术路线与 Blitz、Porofessor 及国服各类助手一致：只读客户端自带的本机 HTTPS API

## 30 秒上手

### 方式一：使用已经打包的 exe

1. 如果已有 Windows 安装包，可以按下面的步骤运行。自行打包请看[从源码打包 exe](#从源码打包-exe)。
2. 解压到任意目录——**整个文件夹一起**，exe 旁边的 `_internal\` 是运行库，别只拿走 exe 一个文件
3. 双击 `LOL黑名单助手.exe`：自动打开浏览器控制台，托盘常驻
4. 想放桌面：右键 exe → 发送到 → 桌面快捷方式（exe 已内嵌图标）

### 方式二：从源码跑

```bash
git clone https://github.com/YaziGener/LOL_Blacklist.git
cd LOL_Blacklist
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 演示模式：内置模拟客户端，不用开游戏，页面上一键推进对局
.venv\Scripts\python main.py --demo

# 真机模式：先启动并登录 LOL 客户端
.venv\Scripts\python main.py
```

控制台默认在 `http://127.0.0.1:8765`。

**先在演示模式里跑一遍**——它会自动往空库里塞几条演示黑名单，你可以点「进入选人 → 对局开始 → 比赛结束」把整个流程走完，不用开游戏。

## 常见问题

<details>
<summary><b>进选人后队友一直"检查中"，或者显示"信息不足"？</b></summary>

这是国服最常见的两种情况，程序都做了处理：

- **进选人瞬间数据还没就绪**：客户端刚进选人时 `champ-select/session` 可能还是空的。程序会等待 session 就绪（最长 12 秒，连续 404 视为已离开选人、直接放弃不空转），就绪后再延迟 1.2 秒重读一次并合并字段，避免读到"半份数据"。
- **队友用了隐藏战绩/名字拿不到**：缺名的队友会并发去反查名字（4 路并发、单个 2.5 秒超时，不串行排队）。确实查不到的，会明确标注**信息不足**——而不是假装安全。
- 命中计数按本局 gameId 去重，同一局的复查/重试不会把次数刷高。
</details>

<details>
<summary><b>结算页卡在"正在获取结算数据"？</b></summary>

国服结算会先进入 `PreEndOfGame`，此时结算接口可能还是 404，所以程序在 `PreEndOfGame / WaitingForStats / EndOfGame` 任一出现时就**立即开始抓取**，不等 `EndOfGame`。

抓取在后台线程进行（单次请求 3 秒超时，绝不阻塞阶段轮询），并做三级降级，任何异常都尽力给你一份可拉黑的名单：

1. `eog-stats-block`（正常路径，10 人完整数据）
2. 最近一局的战绩明细（该环境可用时）
3. 选人阶段记录的我方名单（兜底：至少本队 5 人可拉黑，缺对手会标注）

**先兜底、后补齐**：8 秒拿不到完整名单就先出兜底结果（不让你干等），后台继续尝试最多 120 秒，拿到 10 人完整数据会自动刷新并标为「已补齐」。页面每 5 秒还会轮询一次，即使 SSE 断流也能拿到结果。
</details>

<details>
<summary><b>关着程序打的那几局，为什么历史里没有？</b></summary>

因为程序只在运行中才会观察到结算。不过客户端的本地对局历史里还留着最近几局，所以：

- **启动时自动补录**：程序一连上客户端就会把本地缺失的局补进历史（只做一次，后台进行，不拖慢轮询）；
- **也可手动补**：「对局历史」卡片上的**补全历史**按钮，随时点一次。

补录是"列表拿 `gameId` → 逐个取单局明细拿完整 10 人 → 写进历史"，所以补进来的局**和正常记录的局一样有完整名单**，可以直接拉黑。时间用的是对局真实开始时间，不是补录那一刻。

**能补多久以前的**：取决于客户端缓存了多少局（实测只有最近几局），程序无法拿到更早的。
</details>

<details>
<summary><b>双击了但什么都没发生？</b></summary>

先看是不是**已经在运行了**——程序做了幂等保护，已运行时再启动只会把控制台打开并弹框提示，不会起第二个实例（两个进程同时轮询会互相覆盖数据）。

如果确实起不来，用 `调试.bat` 启动（保留控制台，能看到报错），或看 `%APPDATA%\LOLBlacklist\启动失败.log`。
</details>

<details>
<summary><b>想换端口 / 不让它自动开浏览器？</b></summary>

```bash
.venv\Scripts\python main.py --port 9000      # 换端口
.venv\Scripts\python main.py --no-browser     # 不自动开浏览器(托盘仍在)
.venv\Scripts\python main.py --headless       # 无托盘无浏览器, 只提供 REST 接口
.venv\Scripts\python main.py --diag           # 卡住/异常时导出日志与客户端状态
```
</details>

## 它是怎么工作的

客户端启动时会在本机 `127.0.0.1` 的随机端口上开一个 HTTPS 服务（LCU, League Client Update）：

1. **发现**：从 `LeagueClientUx.exe` 的进程命令行解析 `--app-port` 与 `--remoting-auth-token`；拿不到就回退读安装目录的 `lockfile`（格式 `LeagueClient:pid:port:token:https`）。
2. **鉴权**：`https://127.0.0.1:{port}` + HTTP Basic（用户名 `riot`，密码是那个 token），忽略自签证书。
3. **轮询阶段**：每秒 `GET /lol-gameflow/v1/gameflow-phase`（纯只读）。
4. **选人检测**：阶段为 `ChampSelect` 时读 `/lol-champ-select/v1/session` 的 `myTeam[]`，按 `puuid → summoner_id → 名字` 三级匹配黑名单。
5. **结算抓取**：读 `/lol-end-of-game/v1/eog-stats-block` 组装 10 人名单。

**对局历史为什么自己也存一份**：客户端的本地对局历史有两个限制——列表接口（`/lol-match-history/v1/products/lol/{puuid}/matches`）里每局**只带你自己的那条 `participant`**，想拿完整 10 人得再调一次单局明细（`/lol-match-history/v1/games/{gameId}`）；而且客户端只缓存最近几局。所以程序在结算时自己留存一份（最近 200 局），既能长期保留，也能在客户端关着的时候查。

**程序没开时打的局怎么办**：客户端本地还留着最近几局的记录，程序启动后会**自动补录**一次（读列表 → 逐个取明细 → 写进历史），也可以随时点「对局历史」卡片上的**补全历史**按钮手动补。补录进来的局用对局真实开始时间标注，来源记为 `backfill`。能回溯多远取决于客户端缓存了多少（实测只有最近几局）。

同一 `gameId` 重复写入视为"补齐"而非新增。

### 国服字段校准（实测）

<details>
<summary>字段映射表（升级后接口若有变动，可据此复核）</summary>

| 场景 | 国服真实字段 | 处理 |
|---|---|---|
| 召唤师 / 选人队友 | `gameName` + `tagLine`（`displayName` 是空串） | 名字取 gameName |
| 选人 AI 队友 | 有 `puuid`，无名字、`summonerId=0` | 按 puuid 参与匹配，不误判 |
| 结算 10 人名单 | `eog-stats-block → teams[].players`（不是 participants） | 兼容两者 |
| 结算名字 | 每人 `riotIdGameName` / `riotIdTagLine` | 名称解析 |
| 结算胜负 | `teams[].isWinningTeam`，自己是 `player.isLocalPlayer` | 我方胜负正确 |
| 结算统计 | 大写键 `CHAMPIONS_KILLED / NUM_DEATHS / ASSISTS` | 兼容小写键 |
| 稳定 ID | 结算全员都带 `puuid` + `summonerId` | 对手拉黑后改名也免疫 |

客户端版本更新后字段若有变动，用内置校准工具复核（连真实客户端打印原始 JSON）：

```bash
.venv\Scripts\python main.py --probe
```
</details>

## 数据与隐私

| 文件 | 内容 |
|---|---|
| `data\blacklist.json` | 黑名单：puuid / summonerId / 显示名 / 备注 / 拉黑时间 / 最近命中 / 命中次数 |
| `data\blacklist_history.json` | 对局历史，最近 200 局 |
| `logs\app.log` | 运行日志 |
| `%APPDATA%\LOLBlacklist\settings.json` | 存储目录设置（刻意**不放在数据目录里**，否则"换目录"会变成循环依赖） |

- 项目目录不可写时（比如放在只读位置、或盘符离线），数据与日志会自动回退到 `%APPDATA%\LOLBlacklist\`，并在界面提示，不会丢数据。
- 存储目录可在顶栏「⚙ 设置」里查看与更换：显示数据/历史/日志文件的实际位置，可一键打开到资源管理器；换目录时可选**把现有数据复制过去**（默认勾选，原目录文件保留不删）。
- **删掉那两个 JSON 文件 = 完全清空**，没有任何云端残留。
- 命中计数规则：选人阶段每命中一次 +1。

## 项目结构

```
main.py                      入口(--demo/--debug/--selftest/--probe/--diag/--port/--headless/--legacy-gui)
调试.bat                     带控制台启动(排查报错用; exe 是无窗口程序, 出问题看这个)
lol_blacklist\
  lcu.py                     LCU 发现(进程命令行 + lockfile)、HTTPS 请求封装
  blacklist.py               黑名单存储(三级匹配 / 命中计数 / 备注, 原子写, 旧库自动迁移)
  history.py                 对局历史留存(最近 200 局 / 相遇计数 / 裁剪, 原子写)
  settings.py                设置(存储目录; 与数据目录解耦)
  paths.py                   路径解析(源码运行与打包运行统一, 见下)
  applog.py                  运行日志
  events.py                  阶段状态机: 选人检测、结算抓取(异步 + 兜底 + 补齐)、历史写入
  resolver.py                稳定 ID 提取、本局缓存、名字→puuid 补查、英雄名
  broadcast.py               SSE 广播中心(线程安全, 支持历史回放)
  webui.py                   引擎回调 → 结构化事件(状态采样 + 心跳)
  webapp.py                  FastAPI: 页面 + REST(黑名单/历史/日志/设置) + SSE
  mock_server.py             演示用内存 LCU(与真机同一接口)
  ui.py                      旧版 tkinter 界面(--legacy-gui 用)
assets\webui.html            单文件控制台页面(无外部依赖, 改 UI 不用重新打包)
tools\build_exe.py           打包脚本
tools\check_frontend_api.mjs 前端请求层回归检查
docs\                        截图
```

## 从源码打包 exe

```bash
.venv\Scripts\pip install pyinstaller
.venv\Scripts\python tools\build_exe.py
```

产物在 `dist\LOL黑名单助手\`（onedir）。选 onedir 而不是 onefile，是因为启动快（不用每次把几十 MB 解包到临时目录），而且杀软误报少。

> `paths.py` 是打包环节的关键：打包后 `__file__` 会落在 PyInstaller 的临时解包目录，直接拿它算 `data/`、`assets/`、`logs/` 全是错的。所以路径解析统一走 `paths.project_root()`——它会从 exe 所在目录逐级向上找 `assets/webui.html` 来认出项目目录，因此把 exe 放在 `dist\` 下，数据和页面用的还是项目里那一份，不会另起一份。

## 依赖

**主程序**（`requirements.txt`）：`requests`、`psutil`、`pystray`（托盘）、`Pillow`（图标）、`fastapi` + `uvicorn`（本地 Web）。

**可选**（`requirements-mcp.txt`）：把本项目当作 MCP 服务接入 DeepSeek Harness 等 MCP 客户端时用。装它会让依赖多 18 个包，所以单独拆开。

> MCP 支持目前**尚未完成**（`lol_blacklist/mcp_server.py` 还没写）。另外 `mcp` 2.x 与 1.x 不兼容：1.x 的 `FastMCP` 已改名为 `MCPServer`，网上多数教程还是 1.x 写法。

## 免责声明

仅供个人本地使用，与 Riot Games / 腾讯无关。本项目只读客户端自带的本地接口，不修改游戏、不参与对局操作。腾讯的策略与客户端接口如有调整，可能导致部分功能失效——届时按上面的 `--probe` 复核字段即可。

## 许可证

本项目采用 [MIT](LICENSE)。

第三方组件的许可证见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)——
如果你要用 Releases 里打包好的 exe，建议看一眼：其中 `pystray` 是 LGPL-3.0，
文件里写明了它的源码地址和替换方式。
