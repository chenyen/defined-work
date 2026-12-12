# 网页爬虫

在 Docker 容器里运行的 Python 爬虫。输入一个网址，按链接深度抓取同源 HTML 页面，导出每页的网址、标题、描述和深度。镜像内含 Python 3.13，宿主机需要 Docker 和 Docker Compose。

## 启动网页界面

在项目目录运行以下命令。

```powershell
docker compose up --build -d
```

打开 `http://127.0.0.1:8080/` 查看前台设计。抓取设置包含来源、省市区县联动选择、范围值和关键词。搜索功能待接入。当前可通过下方的命令行方式按网址抓取网页。服务默认通过本机回环地址访问。

区域选择使用 [cn-division](https://github.com/kk-418/cn-division/tree/88f2021ea21769bdb95d93699d8a625fcd9165ef) 的 2026 版数据快照，随项目分发。许可见 [regions-LICENSE.txt](web/regions-LICENSE.txt)。

使用 `docker compose down` 停止服务。机器没有 Docker 时，可在项目目录用 Python 3.13 启动同一个网页界面。

```powershell
python -X utf8 server.py serve
```

## 在 Docker 中使用命令行

在项目目录执行，将示例网址替换为目标网站的起始网址。Compose 会构建镜像并启动一次性容器。抓取结束后，容器会被移除，结果保存在宿主机的 `data/results.json`。

```powershell
docker compose run --rm --build crawler https://example.com/ --max-pages 20 --max-depth 2
```

容器中的工作目录 `/data` 挂载到宿主机的 `./data`。将 `--output` 设为 `.csv` 文件名可导出 CSV。使用绝对输出路径时，请放在 `/data` 下，以便宿主机保留文件。

```powershell
docker compose run --rm crawler https://example.com/ --max-depth 0 --output results.csv
docker compose run --rm crawler --help
```

在 Linux 上，如果需要让生成文件归当前用户所有，可以先执行 `mkdir -p data`，再在 `crawler` 前加入 `--user "$(id -u):$(id -g)"`。

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `--max-pages` | `20` | 起始网址和去重后发现的网址总数上限，包含抓取失败或被跳过的网址 |
| `--max-depth` | `2` | 从起始页出发的最大链接深度，设为 `0` 时只处理起始页 |
| `--delay` | `1` | 相邻 HTTP 请求之间的最短间隔，单位为秒。若站点声明了更长的 `Crawl-delay`，采用站点的值 |
| `--timeout` | `10` | 网络操作的超时设置，单位为秒 |
| `--output` | `results.json` | 输出位置，文件名后缀选择 `.json` 或 `.csv` |

## 抓取范围与结果

从起始 URL 所用的协议、域名和端口范围内跟随链接及重定向。程序先读取 `robots.txt`，遇到 HTTP 404 或 410 时继续抓取。

程序解析服务器返回的 HTML，适用于标题、描述和链接已包含在源码里的网页。每个 HTML 响应最多读取 4 MiB。单页抓取失败时会记录原因，继续处理队列。抓取结果为空时，程序以状态码 `1` 退出。

JSON 和 CSV 都包含 `url`、`title`、`description` 和 `depth`。标题来自 `<title>`，描述来自 `<meta name="description">`。CSV 采用带 BOM 的 UTF-8，可能被表格软件识别为公式的标题和描述会加一个单引号前缀。需要保留原始字段值时，使用 JSON。
