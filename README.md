# 矿井空间信息平台

平台维护三维展示、智能问答、制图、报告和公共接口。各协作组独立完成数据获取、预处理、算法和专题功能，通过 PR 接入。

**开发前先读 [专题接入准则](CONTRIBUTING.md)**。可直接复制[最小联调样例](docs/example_topic)。[PR 模板](.github/pull_request_template.md)列出了验收项。

## 当前范围

- 三维示意模型独立启动，支持全景、地面、地下、旋转缩放、拱门与巷道定位。模型中的巷道控制点仅用于造型，不能用于测量或计算。
- 默认没有业务专题，未加载专题时问答、制图和报告禁用。平台不再读取旧 SQLite、测温点、断面或原有导出目录中的历史文件。旧版二维、剖面和固定题库已移除。
- 接入后，三维视图叠加当前专题点。问答支持点号、概况、平均值、最大值、最小值、异常与缺测。可选 DeepSeek 负责识别问题类型，本地计算数值。
- 可单独生成专题图（PNG、PDF）、文字简报或图文报告（DOCX，可选 PDF）。文件存入 backend/output/topics/，每次生成新文件。

## 本地启动

推荐 Python 3.12、Node.js 24 和 npm。在项目根目录执行以下 PowerShell 命令。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm --prefix web ci
npm --prefix web run build
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
~~~

打开 [工作台](http://127.0.0.1:8765/) 和 [接口文档](http://127.0.0.1:8765/docs)。macOS、Linux 使用 .venv/bin/python，制图时需安装中文字体。开发时可另开终端运行 npm --prefix web run dev，访问 http://127.0.0.1:5173/ 。Vite 代理 /api 至 8765。更新前端后需重新构建供后端托管的页面。

## 可选环境变量

| 变量 | 作用 |
| --- | --- |
| DEEPSEEK_API_KEY、DEEPSEEK_MODEL、DEEPSEEK_TIMEOUT | 用户勾选后才可将问题文本送至 DeepSeek。缺少密钥或服务失败时使用本地规则。 |
| MINE_QGIS_PYTHON | QGIS 的 Python 启动程序。未设置或调用失败时以 Matplotlib 制图。 |
| MINE_SOFFICE | LibreOffice 可执行文件。自动检测失败时只提供 Word。 |
| MINE_OUTPUT_DIR | 导出根目录，下载服务只挂载其 topics 子目录。 |
| MINE_TOPIC_组名大写_FILE | 文件模式的外部成果文件路径，具体示例见接入准则。 |

当前服务用于本地协作联调，无账号和文件权限隔离。请只在可信环境启动。接入生产资料前需完成授权、脱敏、访问控制与坐标配准。旧版界面截图仅作历史记录。
