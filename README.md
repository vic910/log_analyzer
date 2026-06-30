# Log Analyzer

Unity 运行时日志分析工具，支持本地文件拖入和远程压缩日志下载，规则解析免费，按需 AI 分析。

---

## 功能一览

| 功能 | 说明 |
|------|------|
| 拖入文件 | 支持 `.txt` `.log` `.zip` `.gz` `.tgz` `.tar.gz` |
| 链接下载 | 粘贴 URL 一键下载，压缩包自动解压保存到 `downloads/` |
| 规则解析 | 免费，按 EXCEPTION / ERROR / WARNING / INFO 分级 |
| 网络检测 | 自动识别超时、连接失败、HTTP 错误、DNS、SSL 等 12 类网络问题 |
| 过滤搜索 | 按级别勾选 + 关键词搜索 + 只看网络/超时问题 |
| 行号显示 | 列表显示每条记录在原始文件中的行号 |
| 详情面板 | 点击一行展示完整消息和调用栈，文件路径高亮 |
| AI 分析 | 选中一条错误点击按钮，调用本地 Claude CLI 分析根因和修复建议 |
| 打开文件夹 | 跳转到日志文件所在目录并选中文件 |
| 双击跳行 | 双击列表中任意行，用外部编辑器打开日志并跳转到对应行号 |
| 编辑器设置 | 左侧面板选择外部编辑器 exe，下次启动自动恢复 |

---

## 快速开始

直接运行 `LogAnalyzer.exe`，无需安装。

**加载日志的三种方式：**
1. 把日志文件拖入左侧拖拽区
2. 点击"选择文件"从文件浏览器选取
3. 在"下载链接"输入框粘贴 URL，点击"下载并分析"

---

## 双击跳行

双击右侧列表中任意一行，会用外部编辑器打开日志文件并跳转到该行。

**编辑器优先级：**
1. 左侧面板"打开工具"中配置的编辑器（最优先）
2. Notepad++ / Notepad--（自动检测常见安装路径）
3. VS Code（自动检测 PATH 中的 `code`）
4. 系统默认编辑器（无法跳行）

**配置外部编辑器：** 点击"打开工具"右侧的 `…` 按钮选择 exe，设置自动保存到 `log_analyzer_config.json`。

**跳行参数说明：**

| 编辑器类型 | 参数格式 |
|-----------|---------|
| Notepad++ / Notepad-- | `editor.exe -n行号 文件路径` |
| VS Code | `code --goto 文件路径:行号` |

---

## 网络/超时检测

支持以下 12 类网络错误自动识别：

| 类型 | 匹配特征 |
|------|---------|
| 请求超时 | `timed out` / `timeout error/expired` |
| 连接失败 | `connection refused/reset/abort/fail` |
| 网络不可达 | `network unreachable/error/fail` |
| Socket 错误 | `socket/tcp error/exception` |
| HTTP 错误 | `http error` / HTTP 4xx、5xx 状态码 |
| DNS 解析失败 | `dns fail/error/resolve` |
| SSL/证书错误 | `ssl error` / `certificate invalid/expired` / `handshake fail` |
| 无网络 | `no route/internet/connection` |
| 请求失败 | `request fail/error/cancel` |
| UnityWebRequest | `UnityWebRequest.*error` |

> **误报规则**：含 `httpCode,200` 或 `errorType,Success` 的行不触发网络检测。

---

## 目录结构

```
log_analyzer/
├── LogAnalyzer.exe          # 主程序
├── log_analyzer.py          # 源码
├── log_analyzer_config.json # 用户配置（自动生成）
├── downloads/               # 下载/解压的日志文件（自动生成）
└── README.md
```

---

## 重新打包

```bash
cd dev_tools/log_analyzer
python -m PyInstaller --onefile --windowed --name "LogAnalyzer" --collect-all tkinterdnd2 log_analyzer.py
cp dist/LogAnalyzer.exe LogAnalyzer.exe
```

**依赖：**

| 包 | 用途 |
|----|------|
| tkinterdnd2 | 拖拽支持 |
| PyInstaller | 打包为 exe |
| Python 3.x 标准库 | 其余全部功能 |

安装依赖：

```bash
pip install tkinterdnd2 pyinstaller
```

---

## AI 分析说明

点击详情面板右上角"✦ AI 分析这条错误"按钮，调用本地已登录的 **Claude Code CLI**（`claude --print`）分析当前选中的错误。

- 网络类错误会额外提示 AI 分析是客户端/服务端问题、重试机制、超时设置是否合理
- 需要本机已安装并登录 Claude Code CLI，否则按钮调用会报错
- 分析结果追加显示在详情面板底部，不消耗工具自身费用（走本地 CLI）
