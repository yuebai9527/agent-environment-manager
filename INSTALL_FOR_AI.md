# AI 安装指南

此文档供能在用户 Windows 桌面执行命令的 Agent 使用。目标是打开已验证的工作台，让用户在本地选择节点、账号和项目。使用用户的语言报告结果。

## 先检查

1. 确认 Windows、当前用户可写的安装目录和现有版本。默认目录为当前用户的 %LOCALAPPDATA%\Programs\AgentEnvironmentManager。不要在临时解压目录运行正式实例。原工作台正在运行时，先检查本机 18765 端口的 /api/health，核对应用和根目录。如果是已有安装，优先复用。遇到端口冲突不要停止其他进程。
2. 普通安装不覆盖旧版本。用户明确要求升级时，先用「数据与备份」保存工作台数据并在本机保留整个旧目录的副本。检查任务状态，任务进行中、待确认或状态不明时等待。只有工作台确认空闲后才能停止后台。保留所有配置、环境目录、data、backups、脚本、隐藏记录文件和已有 Xray。升级只更新发行包中的程序文件。不要关闭 Agent，也不要更改登录凭据、执行策略、默认浏览器、代理或防火墙设置。
3. 不要读取、回传或打印密钥、登录文件、历史对话、节点密码和浏览器日志。代理信息由用户在本机引导页填写。不要把真实目录、会话 ID 或其他本机数据上传到 GitHub。

## 获取稳定版

仅使用 [yuebai9527/agent-environment-manager 的 Releases](https://github.com/yuebai9527/agent-environment-manager/releases/latest)。从同一稳定版本取得发行 ZIP 和 SHA256SUMS.txt，验证完整性后再解压。以下 PowerShell 片段只适用于全新安装。已存在的目录请先按上一步判断。

~~~powershell
$ErrorActionPreference = 'Stop'
$release = Invoke-RestMethod 'https://api.github.com/repos/yuebai9527/agent-environment-manager/releases/latest'
$tag = $release.tag_name
if ($tag -notmatch '^v\d+\.\d+\.\d+$') { throw 'Invalid release tag' }
$zipName = "agent-environment-manager-$tag.zip"
$targetDir = Join-Path $env:LOCALAPPDATA 'Programs\AgentEnvironmentManager'
if (Test-Path -LiteralPath $targetDir) { throw 'Inspect existing installation before proceeding' }
$stage = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
foreach ($name in @($zipName,'SHA256SUMS.txt')) {
    $url = "https://github.com/yuebai9527/agent-environment-manager/releases/download/$tag/$name"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile (Join-Path $stage.FullName $name)
}
$zip = Join-Path $stage.FullName $zipName
$hash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash
$expected = Get-Content -LiteralPath (Join-Path $stage.FullName 'SHA256SUMS.txt')
if (!($expected -match ('^' + $hash + '\s+\*?' + [regex]::Escape($zipName) + '$'))) { throw 'Checksum mismatch' }
Expand-Archive -LiteralPath $zip -DestinationPath $targetDir
Set-Location -LiteralPath $targetDir
~~~

若在已验证的发行目录中，直接进入下一个步骤。使用 64 位 Python 3.11 或更高版本，包含 Tk 和 pythonw.exe。缺少 Python 时从 python.org 或 Windows 包管理器的官方 Python 包安装到当前账号，确认实际解释器版本。检查 Google Chrome。需要独立终端或 BAT 时还需 Windows Terminal。按需使用各自的官方安装指南补齐用户选择的 Agent，已有的 CLI、账号和提供商设置保持原样。

## 检查与启动

在工作台目录执行以下命令。python 可换成已验证的 Python 绝对路径。

~~~powershell
python install_manager.py
~~~

默认只输出检查结果。缺少 Xray 时可先让用户选择已有的 xray.exe，或在 x64 Windows 运行下列命令。只从 XTLS/Xray-core 的正式发行版取出 xray.exe，校验 GitHub 提供的 SHA-256 摘要。校验失败时停止安装，保留现有文件。

~~~powershell
python install_manager.py --install-xray
~~~

如果用户希望接入当前项目，先运行下面的可选步骤，再启动工作台。普通安装直接跳过。仅使用用户选择的本机路径。支持 codex、claude、antigravity 和 gemini。已有自定义配置可用 --home 指明。仅在当前工具明确提供了本次会话的 UUID 时才传 --sid，无法判断时省略，让用户在界面里选择。禁止猜测最近一次会话或传递额外启动参数。

~~~powershell
python workbench_onboarding.py --agent codex --cwd "D:\Projects\Demo"
~~~

这一步只写入本机的 .proxy-manager-handoff.json。工作台会提示用户核对。若工作台已打开，刷新页面即可。正在执行安装的 Agent 必须先完成当前任务并由用户正常退出，才可恢复同一会话。不要自动关闭当前 TUI。

~~~powershell
python install_manager.py --desktop --start
~~~

此命令保留已有桌面快捷方式，启动或唤回工作台并检查本机健康接口。若 Chrome 未能打开，可在本机浏览器访问 http://127.0.0.1:18765/ 。验证页面能看到「从零开始使用」和「接入已有 Agent」，或已进入用户指定的接入流程。老用户可在系统设置中打开使用引导。

交付时说明安装位置、启动入口和还需要用户完成的操作。用户必须选择并验证 SOCKS 节点。不要代填用户名密码、登录或发送测试消息。若安装失败，说明具体失败项和已完成的步骤，保留可重试状态。
