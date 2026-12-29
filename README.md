# 模拟矿井空间信息平台

桌面端矿井空间信息工作台：三维场景、二维平面、剖面分析、中文问答，以及按需生成专题图和图文报告。

平台中的巷道、断面、温度、图件和报告均为**模拟数据**，仅用于教学演示、功能联调和验收，不用于实际生产决策。

## 功能概览

- **三维 / 二维联动**：查看地面拱门、主巷与支巷、已测断面和测温点；点击对象后多视图同步选中。
- **剖面分析**：纵剖面沿主巷里程展开，横断面展示净宽、净高轮廓；可折叠、可点击断面定位。
- **智能问答**：8 个固定问题支持本地规则直接回答，也支持自由输入；默认不需要配置任何密钥。
- **按需制图与报告**：M01 井上下综合平面图、M02 巷道断面位置图、M03 地表热异常分布图，以及图文报告 / 文字简报。

## 环境要求

- **Python 3.12**（推荐；`python --version` 可确认版本）
- **Node.js 20.19+ 或 22.12+** 与 npm（当前使用 Node 24 验证）
- Windows、macOS、Linux 均可；下面以 Windows PowerShell 为例
- **可选**：QGIS、LibreOffice。未安装也能启动，专题图会自动回退到 Matplotlib 简版制图，报告保留 `.docx`

> 启动只依赖下面的标准命令，不需要额外的本地启动脚本，也不需要预先配置环境变量。

## 启动步骤

### 1. 进入项目根目录

```powershell
cd E:\VScode\system
```

### 2. 创建 Python 虚拟环境并安装后端依赖

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

如果 `python` 不是 3.12，请把命令中的 `python` 换成你机器上 Python 3.12 的可执行文件路径，或先调整 PATH。

macOS / Linux 对应命令：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
```

### 3. 安装前端依赖并构建页面

```powershell
cd web
npm install
npm run build
cd ..
```

构建产物位于 `web/dist/`，后端会直接托管它。

### 4. 启动后端服务

在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

macOS / Linux：

```bash
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

看到 `Uvicorn running on http://127.0.0.1:8765` 即启动成功。

### 5. 打开平台

浏览器访问：

<http://127.0.0.1:8765>

按 `Ctrl+C` 停止后端服务。不要直接双击 `web/dist/index.html`，页面需要通过后端访问。

## 开发模式（改代码后即时预览）

需要同时运行后端和 Vite 开发服务器：

```powershell
# 终端 1：项目根目录，启动后端
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

```powershell
# 终端 2：启动前端热更新
cd E:\VScode\system\web
npm run dev
```

浏览器访问 <http://127.0.0.1:5173>。Vite 会把 `/api` 请求代理到 8765 端口；修改 `web/src` 后刷新页面即可看到变化。发布或使用 8765 端口前，仍需重新执行 `npm run build`。

## 可选功能说明

- **在线问答**：不配置模型密钥时，问答自动使用本地规则，报告使用固定模板，固定问题、定位、制图和报告均可正常使用。
- **QGIS 制图**：没有可用的 PyQGIS 时，专题图自动使用 Matplotlib 简版生成，并在图面标注“模拟数据 · 简版制图”。
- **报告文件**：默认使用 python-docx 生成 Word；检测到 LibreOffice 时同步转换 PDF，否则保留可编辑的 `.docx`。
- 普通问答和定位默认不生成文件；只有明确点击制图、导出或报告动作后才生成新文件。

## 常见问题

### 页面空白、404 或提示前端尚未构建

确认已执行：

```powershell
cd web
npm run build
cd ..
```

然后重启后端。不要直接打开 `web/dist/index.html`。

### 启动时报端口 8765 被占用

先停掉旧的 Python / Uvicorn 进程，再重新启动。Windows 可执行：

```powershell
Get-NetTCPConnection -LocalPort 8765 -State Listen
```

根据返回的 `OwningProcess` 结束旧服务，或直接关闭之前的后端终端。

### 提示 `No module named uvicorn` 或其他模块缺失

确认使用的是项目虚拟环境里的 Python：

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

### 制图或报告生成较慢

首次制图、生成报告或加载中文字体时会慢一些，请等待页面提示完成；报告生成通常需要十几秒。

## 开发与检查

```powershell
cd web

npm run typecheck   # Vue / TypeScript 类型检查
npm run test        # 纯函数单测
npm run test:smoke  # 桌面端界面冒烟（需后端运行，且先启动 npm run dev）
npm run check:ui    # 文字出界/重叠与样式审计（需 npm run dev）
```

界面与启动口径见 [DESIGN.md](DESIGN.md)，界面调整前后的对比记录见 [docs/ui-review/README.md](docs/ui-review/README.md)。

分支说明：

- `main`：初始版本
- `uicheck`：桌面 UI 去 AI 味调整版本（含 DESIGN 与审阅记录）

> 切换分支后如果通过 8765 端口访问，请重新执行 `npm run build`；`web/dist` 是本地构建产物，不会随分支自动切换。

## 项目结构

```text
backend/            FastAPI 后端、模拟数据、制图与报告导出
web/                Vue 3 + Vite 前端
  src/              页面、三维场景、平面图、剖面与样式
  scripts/          smoke 与 UI 文字/样式检查脚本
  tests/            前端单测
docs/ui-review/     界面审阅记录与前后对比截图
DESIGN.md           界面设计口径
```

## 模拟数据范围

统一场景数据为 `demo: true`、期次 `2026-12-01`；入口为地面拱门 `[0,0,0]`，采用局部米制坐标（东 E、北 N、高程 H，Z 轴向上，入口朝 +Y 进入）。主巷约 90 米，弯曲下降，另含支巷、已测断面及测温点。

巷道、断面尺寸、温度、异常状态和据此生成的表格、地图与报告均为演示数据，仅用于首版功能演示、联调与验收，不得用于实际矿山测量、工程设计、安全评价或生产决策。问答与报告只统计本次传入的场景和请求范围，并列极值同时列出，缺观测数据时不补造。
