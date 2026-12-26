# Windows 采集端

采集端运行在安装 LOL 的 Windows 电脑上。它复用现有只读客户端接口，不启动 Web 服务，不需要在电脑上开放入站端口。网页和手机访问同一个服务端。

## 本机模拟

在项目根目录、已安装网页服务和采集依赖的 Python 环境中运行以下命令。演示服务使用临时数据库，重启后需要重新配对。

```sh
python -m cloud --demo
```

在网页「设置」中生成配对码，在另一个终端执行以下命令并按提示输入配对码。

```sh
python -m collector --demo --once --pair --server http://127.0.0.1:8876 --data-dir .local/collector
```

一次运行按顺序发送选人、对局、结算。同一服务再次运行时省略 `--pair` 即可复用配对。去掉 `--once` 后每 12 秒切换场景，按 Ctrl+C 结束。模拟模式仅连接本机，仅使用 FakeLCU。自动化联调可通过进程环境变量 `LOL_PAIR_CODE` 传入一次性配对码。

## 打包与首次使用

安装带 Python 启动器的 Python 3.12 后，可直接双击项目根目录的 `打包Windows采集端.bat`。脚本调用下面相同的步骤，成功后打开 dist 文件夹。也可在 Windows 项目根目录用 PowerShell 手动运行。

```powershell
py -3.12 -m venv .local\venv-collector
.\.local\venv-collector\Scripts\python.exe -m pip install -r collector\requirements.txt pyinstaller
.\.local\venv-collector\Scripts\python.exe tools\build_collector.py
```

1. 将 `dist\LOL黑名单采集端\` 整个目录复制到游戏电脑，保留同目录的 `_internal`。
2. 在已登录的网站「设置」中生成一次性配对码。
3. 双击 `LOL黑名单采集端.exe`，输入网站的完整 HTTPS 地址和配对码。地址只填写协议、域名及必要的端口。
4. 从系统托盘打开网站，确认设备已上线。启动 LOL 后，网站应显示游戏客户端已连接。可在托盘菜单中勾选「登录时启动」，默认关闭。

使用源码时可运行 `python -m collector`。追加 `--headless` 可在终端运行，关闭托盘及交互窗口。重新打包前先退出旧的采集端。旧桌面助手的打包脚本和数据目录不受影响。

## 断线、撤销和本机数据

- 状态变化时及时同步，空闲时约每 4 秒发送一次心跳。连接失败时自动重试，间隔最长 30 秒。网页判断设备离线会等待最后一次心跳超时。
- 已同步过名单后，断网期间仍能使用本机缓存提醒。命中记录和结算先写入本机待传队列，收到服务端确认后移除。重启后继续补传，服务端按对局和名单条目去重。补录范围仍受游戏客户端本地缓存限制。
- 通过网页撤销设备后，采集端下一次收到未授权响应便清除设备令牌并退出。重新启动并输入新配对码即可在原站点恢复同步。更换站点请指定新的 `--data-dir`，旧队列不会自动转发到其他站点。
- 默认工作目录为 `%LOCALAPPDATA%\LOLBlacklistCollector\live`，模拟数据使用同级的 `demo`。Windows 使用当前用户的 DPAPI 保护 `device.dat`。本机 `cache.json` 和 `pending.sqlite3` 包含名单与未确认记录，请勿共享该目录。非 Windows 本机模拟使用仅当前用户可读写的凭据文件。
- 采集端只上传必要的阶段、队友身份、命中及对局字段，不上传客户端凭据、原始响应或调试日志。网页保存的名单会下载到配对设备。撤销设备不会远程清除原电脑已有缓存。
