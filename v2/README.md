# RTD · APS 半导体智能排产工作台 (v2)

RTD · APS v2 是一款面向半导体封测车间的有限产能排产与异常响应工作台，支持多封装混线排程、分工艺 UPH 配置、交互式甘特图拖拽与链路追踪、异常中心报表、计划与实绩偏差看板及本地免 Key 智能助手。

---

## 一键双击启动（无需命令行）

### Windows
- **启动**：直接双击项目根目录的 **[启动RTD-Windows.cmd](启动RTD-Windows.cmd)**（后台静默启动服务并自动打开浏览器 `http://127.0.0.1:8765`）
- **停止**：双击 **[停止RTD-Windows.cmd](停止RTD-Windows.cmd)**

### macOS
- **启动**：在 Finder 中双击 **[启动RTD-macOS.command](启动RTD-macOS.command)**（首次运行若被系统拦截，请右键选择“打开”或先执行 `chmod +x 启动RTD-macOS.command 停止RTD-macOS.command`）
- **停止**：双击 **[停止RTD-macOS.command](停止RTD-macOS.command)**

---

## 首次环境准备

需安装 **Python 3.9+**（Windows 安装时请勾选 *Add Python to PATH*），在项目根目录安装唯一第三方依赖：

```powershell
python -m pip install -r requirements.txt
```

如需命令行直接启动：

```powershell
python backend/server.py --port 8765
```

---

## 核心文档导航

- **算法原理与客户汇报**：[算法设计.md](算法设计.md)
- **MES 系统对接操作与接口规范**：[MES对接接口文档.md](MES对接接口文档.md)
- **产品需求调研与模块规划**：[docs/aps_requirements_and_modules.md](docs/aps_requirements_and_modules.md)
