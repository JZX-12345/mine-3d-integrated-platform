# 模拟矿井空间信息平台（首版）

模拟矿井首版演示：地面拱门、地下巷道三维场景、中文查询与定位、按需生成专题图和图文报告。场景、观测值与图件均为**模拟数据**，详见文末。

## 目录约定

- `backend/`、`web/`：项目后端、前端及其测试与构建配置。
- `README.md`、`启动平台.ps1`、`设置密钥.ps1`：使用说明和启动工具。
- `archive/`：本地归档的方案、规范、调研资料和演示文稿。该目录不参与版本管理，也不影响平台运行；旧文档仅供追溯。

## 直接运行

项目已提供 `.mine-env` 虚拟环境和构建好的 `web/dist` 时，在项目根目录执行：

```powershell
.\启动平台.ps1
```

若 PowerShell 执行策略拦截脚本，可改用：

```powershell
powershell -ExecutionPolicy Bypass -File .\启动平台.ps1
```

启动后浏览器访问 <http://127.0.0.1:8765>，按 `Ctrl+C` 停止。请不要直接双击 `web/dist/index.html`，页面需由后端提供。

启动脚本只使用项目内的 `.mine-env\Scripts\python.exe`，不会改用系统 Python：

- 虚拟环境或 `web/dist/index.html` 缺失时会给出中文提示并退出。
- 若 `D:/Qgis/bin/python-qgis-ltr.bat` 存在且未设置 `MINE_QGIS_PYTHON`，脚本会自动设置该环境变量。
- 其他 QGIS 安装位置可在启动前自行设置 `$env:MINE_QGIS_PYTHON = '启动程序路径'`。
- 若当前进程没有非空的 `DEEPSEEK_API_KEY`，但存在 `.secrets/deepseek.dpapi`，脚本会用当前 Windows 用户的 DPAPI 在内存中解密，并且只为本次启动的 Python 子进程注入该环境变量；服务退出或中断后会自动从当前进程移除，不写回用户或系统环境，也不打印密钥。已有非空环境变量时直接使用它，不读取密文文件。

## DeepSeek 在线模型与密钥

后端读取以下环境变量：

| 环境变量 | 作用 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek 官方 API 密钥；未配置或无法解密本地密钥文件时不发起模型请求，使用本地规则 |
| `DEEPSEEK_MODEL` | 模型名称，默认 `deepseek-flash` |

没有密钥、密钥无效或在线调用失败时，查询自动回退到本地规则，报告正文回退到固定模板，普通问答、定位和制图仍可使用。配置密钥后，规则未识别的自由问句和报告正文草稿会发送到 DeepSeek 在线 API。

### 设置或更新本地密钥

在项目根目录运行：

```powershell
.\设置密钥.ps1
```

脚本仅在 Windows 上运行，使用 `Read-Host -AsSecureString` 让输入在屏幕上隐藏，再用 `ConvertFrom-SecureString` 的当前 Windows 用户 DPAPI 加密，保存到项目 `.secrets/deepseek.dpapi`（目录已加入忽略规则）。保存的是当前用户可解密的密文，不是明文。脚本不回显、不记录密钥；输入为空时不会改动已有文件。

**不要把明文密钥写入启动脚本、README、源码、配置文件或提交记录，不要把密钥放在命令行参数里，也不要截图外传。** 本项目不在 README 中提供明文输入或明文赋值的命令。若密钥文件损坏、被其他 Windows 用户或机器加密，启动脚本只提示无法解密，不显示密文或密钥，并继续以规则模式运行；重新运行设置脚本即可。

### 如何轮换密钥

1. 在运行平台的窗口按 `Ctrl+C` 停止服务。
2. 重新运行 `.\设置密钥.ps1`，在隐藏提示中输入新密钥；脚本会覆盖 `.secrets/deepseek.dpapi`，旧密文不再保留。
3. 重新运行 `.\启动平台.ps1`，新启动的 Python 子进程才会读取并使用新密钥。
4. 确认新密钥可用后，到 DeepSeek 控制台撤销或删除旧密钥。

如原窗口使用外部注入的 `DEEPSEEK_API_KEY` 环境变量，环境变量优先于密文文件；请关闭该窗口并新开 PowerShell 后再运行启动脚本。DPAPI 密文绑定当前 Windows 用户，换用户或换机器后需要重新运行设置脚本。怀疑密钥泄露时，应立即在 DeepSeek 控制台撤销并重新生成，再按上述步骤轮换；不再使用本地保存时，可删除 `.secrets\deepseek.dpapi`。

## 从头安装

需要 Python 3.12，以及用于重新构建前端的 Node.js 与 npm。

```powershell
# 1. 在项目根目录创建虚拟环境并安装后端依赖
python -m venv .mine-env
.\.mine-env\Scripts\python.exe -m pip install -r backend\requirements.txt

# 2. 安装前端依赖并构建 web/dist
Set-Location web
npm install
npm run build
Set-Location ..

# 3. 可选：设置 DeepSeek 在线模型密钥（隐藏输入）
.\设置密钥.ps1

# 4. 启动
.\启动平台.ps1
```

后端依赖已包含 FastAPI、Uvicorn、NumPy、Matplotlib 和 python-docx。**不要提交 `.mine-env`、`.secrets` 或真实密钥。**

## QGIS、制图与报告

- 三套地图预设：`M01` 井上下综合平面图、`M02` 巷道断面位置图、`M03` 地表热异常分布图；布局参数在 `backend/templates/map_layouts.json`。
- 配置 `MINE_QGIS_PYTHON`（或启动脚本自动发现 QGIS）时，由独立 PyQGIS 进程按本次请求数据出图，输出 PNG 与 PDF。
- 未配置 QGIS、启动失败或 PyQGIS 不可用时，自动改用 Matplotlib Agg 中文简版制图，图面明确标注“模拟数据 · 简版制图”。
- `report` 使用 python-docx 生成 Word 正文与统计表；`report_map` 额外生成并在正文中插入对应的专题图。检测到 LibreOffice 时同步转为 PDF，否则保留可编辑的 `.docx`。
- 普通问答和定位默认不生成文件；只有用户明确要求制图、导出或报告时才生成新文件。

## 模拟数据范围

本平台为实习与首版验收用的**模拟矿井**，不是真实矿区系统。统一场景数据为 `demo: true`、期次 `2026-12-01`；入口为地面拱门 `[0,0,0]`，采用局部米制坐标（东 E、北 N、高程 H，Z 轴向上，入口朝 +Y 进入）。主巷约 90 米，弯曲下降，另含支巷、已测断面及测温点。

巷道、断面尺寸、温度、异常状态和据此生成的表格、地图与报告均为演示数据，仅用于首版功能演示、联调与验收，不得用于实际矿山测量、工程设计、安全评价或生产决策。问答与报告只统计本次传入的场景和请求范围，并列极值同时列出，缺观测数据时不补造。
