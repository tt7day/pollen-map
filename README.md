# pollen-map · 全国花粉过敏风险地图

按日展示全国 **31 个省 / 53 个城市** 的花粉过敏风险等级，支持时间轴回放、省份下钻到地市、城市趋势曲线与实测锚点对照。桌面端与移动端两套页面，数据同源。

![桌面端](docs/screenshot-desktop.png)

![移动端](docs/screenshot-mobile.png)

## 功能

- **逐日地图回放**：从 2025-01-01 起的时间轴，可播放（3 档速度）、拖动、单日查看
- **等级着色**：1 很低 → 5 很高，5 级色阶；无数据省份单独样式
- **省份下钻**：点击省份进入地市视图，可返回全国
- **城市排行与趋势**：右侧列出省内城市当日等级，并画该城历史曲线
- **实测锚点**：在曲线上标注有公开报道的真实观测值（如某日某地 ≥391 粒/千mm²）
- **双端自适应**：按 UA 自动分流，移动端走独立布局
- **全自动更新**：容器内每天 09:30 自动采集 + 重建页面，无需人工干预

## 架构

```
中国天气网花粉接口
        │  每天 09:30（容器内定时器，Asia/Shanghai）
        ▼
  daily_fetch.py ──► pollen.db (SQLite) ──► rebuild_map.py ──► national_2year.json
                                                                    │
                                                          模板注入（桌面 / 移动）
                                                                    ▼
                                              index.html / mobile.html（数据内嵌）
                                                                    │
                                            server.py :9032（Python 标准库 HTTP）
                                                                    ▼
                                                     nginx（可选） → 用户浏览器
```

单进程、零外部依赖：不依赖数据库服务、Redis 或前端构建链，全部逻辑在一个 Python 进程里（HTTP 服务 + 每日采集 + 页面重建）。容器常驻内存约 50 MB。

## 目录结构

```
.
├── server.py                  # HTTP 服务 + 每日调度器 + /api 接口
├── daily_fetch.py             # 采集：逐城请求天气网接口 → 写入 SQLite
├── rebuild_map.py             # 聚合 → 生成 national_2year.json → 注入模板
├── fetch_backup.py            # 应急数据源（和风天气，默认休眠，见下文）
├── db_init.py                 # 建表 + 历史回填（一次性初始化用）
├── city_list.json             # 53 城市清单（拼音 / 中文 / 城市码）
├── nat_map_template.html      # 桌面端模板（占位符 __NAT_DATA__ / __CHINA_GEO__）
├── mobile_map_template.html   # 移动端模板
├── Dockerfile
├── docker-compose.yml
├── backup.sh                  # 每日备份（SQLite 在线快照 + 校验 + 保留 14 天）
├── healthcheck.sh             # 一键巡检，输出单行 JSON
├── qweather.json.example      # 应急源配置模板（真实配置勿入库）
├── deploy/
│   └── nginx-pollen-map.conf  # nginx 反代示例（含 gzip / 缓存 / 接口白名单）
├── scripts/
│   └── fetch-assets.sh        # 下载三方静态资源（china.json / geo / echarts）
└── docs/                      # 截图
```

## 快速开始

```bash
# 1) 取代码
git clone <repo-url> pollen-map && cd pollen-map

# 2) 下载三方静态资源（china.json、省级边界、ECharts，约 7 MB）
bash scripts/fetch-assets.sh

# 3) 启动（首次会自动建库并采集一次，约 40 秒后页面就绪）
docker compose up -d
curl -s http://127.0.0.1:9032/api/status

# 4) 浏览器打开
open http://127.0.0.1:9032/
```

无 Docker 也可直接跑（仅需 Python 3.9+，无第三方库）：

```bash
python3 server.py        # 监听 0.0.0.0:9032，可用 PORT 环境变量改端口
```

## 配置

| 项 | 方式 | 说明 |
|---|---|---|
| 监听端口 | 环境变量 `PORT` | 默认 9030，compose 里设为 9032 |
| 时区 | 环境变量 `TZ` | 建议 `Asia/Shanghai`，影响定时采集时间 |
| 城市清单 | `city_list.json` | 增删城市：`en` 拼音、`cn` 中文、`id` 天气网城市码，改完重启容器 |
| 应急数据源 | `qweather.json` | 见「应急源」一节，默认不启用 |

## HTTP 接口

| 路径 | 说明 |
|---|---|
| `/` | 桌面端（移动端 UA 会 302 到 `/mobile.html`） |
| `/mobile.html` | 移动端页面 |
| `/api/status` | 最近一次采集结果（`last_run` / `last_ok` / `detail`） |
| `/api/refresh` | 手动触发一次采集（建议仅限内网，nginx 示例里已做白名单） |

## 数据模型

```sql
city(id TEXT PRIMARY KEY, name TEXT, province TEXT)                 -- 城市 → 省份
pollen(date TEXT, city_id TEXT, level INT, source TEXT,             -- 每日等级，主键(date, city_id)
       PRIMARY KEY(date, city_id))
anchor(date TEXT, city_id TEXT, value REAL, unit TEXT,              -- 实测数值锚点
       note TEXT, source TEXT, PRIMARY KEY(date, city_id))
fetch_log(ts TEXT, ok INTEGER, detail TEXT)                         -- 每次采集的成败与统计
```

**口径说明（重要）**

- 等级 `1 很低 / 2 低 / 3 中 / 4 高 / 5 很高`；接口返回 `levelCode=0`（未检测到花粉）**不入库**
- 省级取值 = **省内各城最大值**（按「最高风险区」定级），城市级缺口用省级值兜底
- `source` 优先级（覆盖关系）：`backfill:national_2year` < `qweather:api` < `weather.com.cn:api:history` < `weather.com.cn:api`
- 同一 `(date, city_id)` 只有一行，数据源靠覆盖生效、不并存

**已知现象：非花粉季的城市级数据会停更**

因为 `levelCode=0` 被丢弃，进入淡季后多数城市当天没有新值（例如十月下旬逐日有值的城市从 31 个降到 8 个），城市级序列会沿用旧值并由省级值兜底；省级地图仍正常（省内取 MAX）。这是原设计的取舍，不是故障。若希望「没有花粉」也显示为 1 级，需要在 `daily_fetch.py` 里把 0 映射为 1 并统一历史口径。

## 应急数据源（默认关闭）

`fetch_backup.py` 集成了和风天气的「花粉过敏指数」（`type=7`），用于主源**大面积断流**时保住服务可用性。

⚠️ 它与主源**不是同一个指标**：主源是花粉浓度实测等级（站点观测，非花季无值），和风是按气温/湿度/风速等气象条件**推算的过敏风险指数**（四季都给 1~5 级）。实测比对平均偏高约 2.25 级，**不能当作等效数据填补日常缺口**，因此默认关闭，且仅在「失败城市占比 ≥ `min_fail_ratio`（默认 0.6）」时才会被动触发。

启用方式：复制 `qweather.json.example` 为 `qweather.json`，填入控制台给的 API Host 与 API Key，并把 `enabled` 设为 `true`。

> **凭据安全**：`qweather.json` 已在 `.gitignore` 中。请勿把任何密钥、服务器地址、证书私钥提交到仓库。

## 部署（HTTPS）

`deploy/nginx-pollen-map.conf` 是一份可直接改用的反代示例：应用只监听 `127.0.0.1:9032`，由 nginx 对外提供 HTTP → HTTPS 跳转、gzip（单页约 700 KB 压到 230 KB）、静态资源长缓存，并对 `/api/refresh` 做本机白名单。

把文件里的 `__DOMAIN__`、`__APP_PORT__` 替换成实际值即可。国内服务器若未完成 ICP 备案，80/443 会被运营商/云厂商封锁，可先用非标端口（示例用 9030/9031）。

## 运维

```bash
bash healthcheck.sh     # 巡检：容器 / 入口 / 采集结果 / 数据新鲜度 / 证书剩余天数 / 磁盘
bash backup.sh          # 备份：SQLite 在线快照 + 页面 + 每周源码包，默认保留 14 天
```

建议的 cron（采集 09:30 之后）：

```cron
0 10 * * * /bin/bash /path/to/pollen-map/backup.sh >/dev/null 2>&1
```

`healthcheck.sh` 接受 `POLLEN_URL` / `POLLEN_CERT` / `POLLEN_DB` 环境变量覆盖默认值；`backup.sh` 接受 `POLLEN_DIR` / `POLLEN_BACKUP_ROOT`。

## 数据来源与免责声明

- 花粉等级数据来自中国天气网公开花粉频道接口，仅用于个人学习与非商业展示；
- 地图边界数据来自阿里 DataV GeoAtlas，三方地图数据的版权与合规要求归原提供方，**公开展示请遵守相关测绘规定并标注审图号**；
- 页面中的等级为公开数据聚合结果，不构成医疗建议，过敏人群请以当地气象/医疗机构发布为准。

## 许可证

[![License: CC BY-NC 4.0](https://img.shields.io/badge/License-CC%20BY--NC%204.0-lightgrey.svg)](LICENSE)

本项目采用 **知识共享 署名-非商业性使用 4.0 国际（CC BY-NC 4.0）** 许可协议，完整法律文本见 [LICENSE](LICENSE)，版权与免责声明见 [NOTICE](NOTICE)。

简单说两件事：

| 条款 | 含义 |
|---|---|
| **署名（BY）** | 转载、引用、二次开发，都须注明原作者与项目地址 |
| **非商业（NC）** | 不得用于商业目的：付费产品、商业服务、以营利为目的的再分发都不行 |

> 本协议**不限制修改后的发布协议**：他人可以基于本项目二次开发，并以自己选择的协议发布，只要仍满足署名与非商业两条。需要商业授权（解除非商业限制）请联系作者。

**推荐的引用方式**（请在文末或页脚注明）：

```
来源：pollen-map · 全国花粉过敏风险地图
作者：tt7day
地址：https://github.com/tt7day/pollen-map
许可：CC BY-NC 4.0
```

网页中可直接使用这段 HTML：

```html
<p>数据与图表来源：<a href="https://github.com/tt7day/pollen-map">pollen-map</a>
by <a href="https://github.com/tt7day">tt7day</a>，许可协议
<a href="https://creativecommons.org/licenses/by-nc/4.0/">CC BY-NC 4.0</a></p>
```

需要商业授权（去掉"非商业"限制）请与作者联系。

**例外说明**：

- 三方资源不适用本协议：ECharts 遵循 Apache-2.0；中国天气网花粉数据、阿里 DataV 地图边界数据归各自提供方所有，请遵守其条款与相关测绘规定；
- Creative Commons 官方并不推荐将 CC 协议用于软件代码（其条款未涉及专利与源码分发细节）。若你更看重软件层面的严谨性，可改用 [PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0/)，同样禁止商业用途；本项目选择 CC BY-NC 4.0 是为了让"署名 + 禁商用"这件事对中文使用者更直观。
