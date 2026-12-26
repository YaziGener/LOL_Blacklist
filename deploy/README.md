# 个人站点部署预案

本地开发和演示不需要访问服务器。这里沿用同机分发工具的 Compose 与宿主机反向代理方式，独立安装到 `/opt/lol-blacklist`，Compose 项目名为 `lol-blacklist`。站点、数据卷、账号和设备配对码都独立。不要复制其他项目的环境文件，也不要覆盖现有 Caddy 配置。

## 准备

1. 正式部署前核对服务器架构、Docker Compose、入口代理及端口占用情况。示例使用服务器回环端口 8876。若已占用，调整 `LOL_PORT` 和反向代理目标端口。无须开放 8876、旧版 8765 或游戏端口。
2. 只传部署所需源码与模板。排除 `.env`、`.cloud/`、`.venv/`、`.local/`、`data/`、`logs/`、`backups/`、`node_modules/` 和所有真实数据。构建另由 `.dockerignore` 白名单限制。
3. 创建本站专用的 `.env`，复制 `.env.example` 中的字段。若使用 sslip.io，把文档示例主机名换成 `lol.<用短横线分隔的公网IPv4>.sslip.io`。LOL_ORIGIN 包括 https 协议，不带路径。先验证 DNS 解析、现有站点规则和公网 HTTPS 条件。
4. 登录账号由初始化命令创建，不使用演示密码。使用单个服务进程运行，SSE 消息通知和请求限流在该进程内。

## 首次安装

以下命令在服务器上本项目的独立目录执行，需提前写好本站环境文件。初始化使用交互终端，密码无需写入命令行。

```sh
docker compose config --quiet
docker compose build web
docker compose run --rm web --init
```

如要导入，在启动服务前，将已备份的旧版数据目录只读挂载到一次性容器。下例中的路径需要换成安全存放的实际副本位置。也可挂载包含网页导出包的目录，将命令末尾改为 `--import-data /import/lol-blacklist.json`。

```sh
docker compose run --rm -v /私有数据副本:/import:ro web --import-data /import
docker compose up -d web
docker compose ps
```

容器用户为 UID 10001，确保导入副本允许该用户读取。首次安装完成后无需重复初始化。数据库与最近 7 份每日备份放在本站专用命名卷 `assistant-data` 中。不要使用删除卷的下线命令。可用 `docker compose cp web:/data/backups ./backups` 取出已有备份，后续另行保存到受保护的异地位置。

## 站点入口与验收

- 若宿主机已使用 Caddy，参考 [Caddyfile.example](Caddyfile.example) 向原配置追加独立站点，保留原有域名与路由。检查完整配置后再平滑重载。若已有其他入口代理，复用现有代理并保留原始 Host、Origin 和 SSE 流式响应，避免另一个服务抢占 80 或 443。
- 用手机网络和电脑分别打开正式 HTTPS 地址，检查证书和登录。未登录访问 `/api/blacklist` 与 `/events` 应返回 401。确保没有本地日志、打开目录、演示切换或公开注册入口。
- 在 Windows 上运行采集端并配对。验证选人、结算、跨端修改备注、断线重传、撤销设备和备份恢复。手机关闭网页后不承诺后台推送。
- 更新前备份个人库并核对可恢复性，保留前一个可用镜像。回滚时停止本站服务后恢复匹配版本，避免服务运行中直接覆盖 SQLite 文件。
