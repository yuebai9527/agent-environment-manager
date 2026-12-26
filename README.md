# Agent环境管理器

工作台侧栏的「使用帮助」包含关键名词、操作步骤和界面截图。

## 快速开始

1. 在 Windows 上安装 Python 3.11 或更高版本、Windows Terminal，以及 Xray。需要使用哪个 Agent，就单独安装它的 CLI。
2. 将发行 ZIP 解压到可写目录，双击 `z-run-proxy-manager.bat`。后台就绪后，Google Chrome 会打开独立的工作台窗口，地址仍是 `http://127.0.0.1:18765/`。如果有多个 Chrome 配置文件，可以使用 `--chrome-profile "Profile 1"` 指定原工作台使用的配置文件。
3. 首次运行会创建空配置。工作台会提示选择 `xray.exe`。工作台目录或 PATH 中的 Xray 会自动预填。可直接连接 SOCKS 节点，也可选择已有的本地 SOCKS5 上游。
4. 添加 SOCKS 节点，保存并应用链路，测试本地端口。然后在「Agent 环境」中创建或登记环境，按所需节点生成 BAT。

管理器使用 Python 标准库。原生输入框需要 Python 安装中的 Tcl/Tk 组件。

升级前先备份旧目录。关闭旧工作台，将新版本源码覆盖到旧目录后重新启动。保留 `chain-new.json`、`chain-new.xray-path`、本地记录、备份和生成脚本目录。回退时恢复上一个版本的程序文件。

节点排序和测试结果保存在项目目录的 `node-display.json`，同一台电脑上的不同浏览器共享这份数据。升级后先用原来使用的浏览器打开工作台，自动导入原有排序和测试记录。其他浏览器首次打开时可补充更近的测试结果，保留已导入的排序。国旗根据测试记录里的出口属地显示。

再次打开启动快捷方式会唤回已有的 Chrome 工作台窗口。关闭窗口后，后台继续运行。后台进程异常退出时，启动器会自动重启并逐步延长重试间隔，最长等待 60 秒。服务正常启动后，连续 6 次健康检查失败还会额外复查一次，确认仍无响应才会重启。已开的页面会自动重连。在侧栏选择 **停止工作台后台** 可以主动停止，Xray 和已打开的 Agent 终端继续运行。项目目录中的 `.proxy-manager-18765.log` 记录启动和恢复情况，`.proxy-manager-18765-backend.log` 记录后台进程的输出。

### 后台连接与卡顿诊断

- 页面等待后台超过 2.5 秒时会显示响应较慢。首次连接检查失败后会自动重试，连续失败时显示正在重连。只有主动停止后台才会提示已停止。同一个后台恢复响应时会保留当前页面，无需手动刷新。
- 工作台优先调用 Windows 本机接口查询监听端口和 Xray 状态，无法读取时回退到 PowerShell。页面在 1 秒内的重复刷新可共用一次查询结果。测试连接、应用链路和打开上游程序会重新核实运行状态。
- 默认端口下，`.proxy-manager-18765.log` 记录健康检查的超时阶段和恢复时间。`.proxy-manager-18765-diagnostics.log` 记录耗时达到 500 毫秒的请求。窗口事件流保持长连接，正常连接时长不计入慢请求。
- 守护程序发现超时会通过本机事件通知后台采集线程调用栈。后台也会检查主循环和关键接口的延迟。两次采集至少间隔 5 秒。若进程彻底失去响应，可能无法写出调用栈。诊断日志仅记录接口类别、时间、进程和线程编号、代码文件名、行号及函数名，不记录请求参数、令牌或消息正文。日志达到约 2 MB 后轮换，额外保留上一份。

## 界面截图

示例使用文档专用 IP、演示目录和占位会话 ID。

**工作台与 Codex TUI**。左侧浮窗中高亮的「功能开发」对应右侧 Windows Terminal 中的同名标签。右侧是真实运行的 Codex TUI，使用本地演示响应展示示例项目的目录结构。

[![完整工作台页面与 Codex TUI 并排显示，浮窗中高亮功能开发窗口](help/screenshots/readme-nodes.png)](help/screenshots/readme-nodes.png)

**Agent 环境**页集中管理 Claude Code、Codex 和 Antigravity（`agy`）的配置目录，可为同一环境生成多个节点的 BAT。

[![Agent环境管理器的完整环境管理页面，列出 Claude Code、Codex 和 Antigravity](help/screenshots/readme-environments.png)](help/screenshots/readme-environments.png)

## 节点与入口

- **SOCKS 节点**：查看、修改、删除现有上游节点。支持手动填写 IP 或域名，也可以在快速导入中粘贴 `HOST:PORT:USER:PWD`，例如 `socks.example.com:1080:user:password`。代理密码使用关闭自动填充的普通文本框。
  IPv6 使用 `[IP]:PORT:USER:PWD`，密码可以包含冒号；无需认证时用户名和密码同时留空。
- **节点备注**：点 IP 旁的 **编辑备注** 图标单独保存。鼠标悬停时会显示操作名称。备注保存在本地 `node-notes.json` 中，支持搜索和备份恢复。
- **本地地址与端口**：新增节点时自动分配一个 SOCKS5 端口和一个 HTTP 端口，其他软件可直接使用这组端口。
- **旧入口**：在 **本地地址与端口** 列点击缺失协议旁的加号。本机免认证的 SOCKS5 可直接补一个 HTTP 端口。其他旧入口可另建一组本机端口。
- **编辑或删除节点**：更新 `chain-new.json` 中的节点、入口和路由。端口或出口地址变化后，可点击 **Agent 启动脚本** 列的加号重新生成。节点有多个入口时，可从端口编辑弹窗单独删除一个入口。
- **自动分配端口**：跳过配置中已使用和本机已占用的端口。需要修改某个端口时，点该端口旁的铅笔图标。

出口国旗由 IPIP 返回的属地判断，图片来自 [Flagpedia](https://flagpedia.net/download/images)。第三方素材见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

Agent 启动脚本使用 `use-proxy-new.ps1`，在 工作台目录 打开终端，并提供出口 IP 标题、HTTP/SOCKS 校验及 IPIP 属地显示。

## Agent 环境和启动脚本

1. 在 **Agent 环境** 页点 **新建环境**，选择厂商和父目录。默认父目录是 `%LOCALAPPDATA%\AgentEnvironmentManager\agent-profiles`，可通过 Windows 文件夹选择器更换。工作台会预览并创建符合命名规则的子目录。
2. 点 **登记已有环境**，可选本机环境目录或导入 Agent BAT。工作台根据原生配置识别厂商，确认时再次校验。导入 BAT 只登记环境目录，IP 和端口不参与登记。需要查找项目里已有的启动脚本时，点 **扫描工作台脚本**。
3. 点环境行的 **生成 BAT**，勾选一个或多个终端入口，核对 IP、端口和文件名再生成。也可以从 **SOCKS 节点** 页选择已有环境，或打开同一个新建流程。
4. **查看脚本** 会列出已生成的 BAT。入口发生变化时，可重新生成。**移除记录** 需要确认，环境目录、登录凭据和 BAT 都会保留。

SOCKS 节点页独立显示 **关联的 Agent 环境** 和 **Agent 启动脚本**。点击环境名称可打开配置目录，点击 BAT 文件名启动终端，旁边的文件夹图标用于打开脚本目录。

Antigravity CLI（`agy`）归入「Windows 当前环境」。环境页显示当前 Windows 用户的默认配置目录 `%USERPROFILE%\.gemini\antigravity-cli`，可直接打开该目录。打开对应 BAT、确认代理校验通过后运行 `agy`。配置和登录仍由 Antigravity 管理。[Google Antigravity CLI 配置文档](https://antigravity.google/docs/cli/using/)

实验性功能 **Antigravity ACP（独立登录）** 可为每个账号创建独立目录，默认预填 `agy-1`。打开 BAT，在代理验证通过后运行 `agy-acp-login`。登录凭据由 agy 保存在该目录的 `antigravity-acp\antigravity-oauth-token`。生成结果会给出 ACP 客户端的 `command` 和 `args`，可以用于客户端自定义 Agent 配置。支持 Windows BAT 的客户端也可调用同一个 BAT 并传入 `--stdio`。普通 `agy` 仍使用它原来的登录环境。Windows 版以 `agy 1.5.25` 为兼容基线。该模式依赖未公开参数，升级 agy 后请重新验证。

| Agent | 官方环境变量 | 自动准备的内容 |
| --- | --- | --- |
| Claude Code | `CLAUDE_CONFIG_DIR` | 独立配置目录，`settings.json` 指定 `forceLoginMethod: claudeai` |
| Codex | `CODEX_HOME` | 独立目录，`config.toml` 指定 `cli_auth_credentials_store = "file"` 和 `forced_login_method = "chatgpt"` |
| Gemini CLI | `GEMINI_CLI_HOME` | 独立根目录及 `.gemini`，`settings.json` 指定 Google OAuth 登录并排除项目环境中的认证变量 |

例如为 `192.0.2.31` 分别选择三个 Agent 进行生成，得到：

```text
startWtByProxy-192.0.2.31-Claude-1.bat
startWtByProxy-192.0.2.31-Codex-1.bat
startWtByProxy-192.0.2.31-Gemini-1.bat
```

同一 IP 的多个终端入口沿用现有端口后缀，再追加 Agent 名称。脚本名根据环境目录最后一级名称生成。对已有环境再次生成时，同名文件会追加 `-2`、`-3` 等后缀。
原有通用 BAT 保留。打开 Agent BAT 后，终端会设置该 Agent 的官方环境变量，
然后设置并检测代理；在其中手动执行 `claude`、`codex` 或 `gemini` 即可。
窗口用青色打印 Agent 名称、环境变量名和解码后的完整路径，与绿色的 Proxy 信息区分；Gemini 还会打印实际的 `.gemini` 目录，例如：

```text
Agent: Codex / CODEX_HOME=D:\123
```
新建环境时会准备目录和初始配置。首次使用这个环境时登录目标账号。此后为它生成的 BAT 都会继续使用同一目录和登录信息。

新隔离 BAT 使用 `-NoProfile`，避免 PowerShell 配置重新注入其他账号的密钥；
新生成的脚本从工作台目录打开终端。
这两个项目原本是管理工具的隔离标记和空工作区，并非 Agent 自身要求，移除后隔离逻辑通过原生配置文件工作。
启动时不再打印 `Login isolation` 和 `Workspace` 状态行。
终端会清理所选 Agent 的继承认证变量，并提供同名 `claude` / `codex` / `gemini` 命令：

- Claude：固定独立配置目录，只加载 user 设置，避免项目设置带入 API Key 或 credential helper。
- Codex：每次调用都指定文件凭据、ChatGPT 登录和 OpenAI provider，凭据写入该 profile 的 `auth.json`。
- Gemini：清理 API Key、云平台认证与共享存储选择，使用独立 `.gemini/oauth_creds.json`。
  如果切换到含认证覆盖的项目（如 `.env` 中的 `GEMINI_API_KEY` 或项目 auth 设置），会明确报错，不使用那个身份，也不修改项目。

已有系统凭据、全局环境、浏览器登录和其他终端均不更改。组织强制策略仍适用；
这是登录配置隔离，不是 Windows 用户或文件访问权限隔离。首次浏览器授权时仍须确认所选账号。

生成文件保留当时的 IP、端口和自动创建的目录，是独立的启动文件。以后修改节点或入口，需要重新生成 Agent BAT；
旧文件不会随着编辑、删除节点或恢复配置而被改写或删除。可直接在文件夹中手动删除不需要的生成文件。
工作台把环境名称、目录和脚本关联记在项目目录的 `agent-environments.json` 中。登录凭据继续保存在各 Agent 的环境目录中。
WT 窗口记录的改名弹窗可搜索并翻页浏览内置的 Unicode Emoji 18.0 标识，也可选择图片作为标识。图片按 emoji 的尺寸等比例显示，每条记录保存其中一种标识。选好后点击保存才会更换或清空，标识显示在记录左侧、输入框标题旁和发送提示上，并随该条记录保留和恢复。
点击运行中的 WT 窗口记录会定位终端，并在该记录的关闭按钮旁打开输入框。对应的记录使用与输入框一致的深蓝配色，并显示「输入中」。输入框随内容增高，超过 12 行可滚动。用资源管理器复制文件或目录后，按 Ctrl+V 可在光标处插入绝对路径。按 Enter 收起输入框并发送，按 Shift+Enter 换行。发送提示显示工作台向终端送入文字和提交键的情况。移开鼠标或按 Esc 收起，未发送的草稿会保存在本机，重启后台后仍可恢复。使用前台发送时，若多行粘贴触发 Windows Terminal 确认，工作台会保留草稿并停止自动提交。

在 WT 浮窗搜索框里可以用方向键选中运行中的窗口，按 Enter 打开输入框。点击路径前的文件夹图标会在资源管理器中打开工作目录。草稿用圆点标记，再次打开会恢复文字和光标位置。暂停输入约 0.6 秒或收起输入框时会保存草稿，持续输入时约每 2 秒保存一次。意外断电或进程崩溃可能丢失最后一次保存后的修改。发送提交键后会清除草稿，提交未确认时保留草稿，请先在 WT 核实再重发。按 Ctrl+V 粘贴截图时，工作台会在工作台目录的 `data/screenshots/YYYY-MM-DD` 下保存 PNG，并在光标处插入绝对路径。发送提示出现在输入框中央，失败提示会保留到用户点击关闭。

拖动输入框标题栏可移动，拖动右下角可缩放。每条 WT 记录会记住自己的位置和大小，重启工作台后也能恢复。双击右下角可恢复随内容自动调整大小。

从工作台新开的 Codex、Claude Code、Gemini CLI 和新版 Antigravity CLI 终端会登记本地回复回调。后台窗口回复完成时，会弹出提示并在记录上标记「有回复」。点击提示、记录标记或侧栏未读按钮可查看对应终端。现有的 Agent 会话可在下一次从工作台打开后使用这项功能。Codex 若要求审核，可在 `/hooks` 审核工作台的回复回调。
点击工作台中的 BAT 文件名可打开终端，旁边的按钮可编辑脚本或打开所在目录。悬停顶部的 **设置终端** 和 **设置编辑器** 可查看当前 EXE 的绝对路径。可以更换程序，或点击 **恢复默认** 后保存。默认使用 Windows Terminal 的 `wt.exe` 和 Windows 记事本。
**生成 Agent BAT 不改写 `chain-new.json`，无需为此重启 Xray。**
目录要求 Windows 绝对路径；生成的 BAT 使用 UTF-8 Base64 参数，由 PowerShell 在新终端中解码，
支持中文、空格和合法的特殊字符，不受 CMD 的 `%` 展开或 Windows Terminal 的环境继承影响。
例如 `RDpcMTIz` 解码后是 `D:\123`；这是传参编码，不是加密，终端会显示解码后的路径。

官方说明：[Claude Code](https://code.claude.com/docs/en/env-vars#claude_config_dir)、
[Codex](https://developers.openai.com/codex/config-advanced/#config-and-state-locations)、
[Gemini CLI](https://geminicli.com/docs/reference/configuration/#environment-variables)。

更新管理工具后，关闭原管理窗口，重新运行 `z-run-proxy-manager.bat` 并刷新网页以加载新功能。

## 保存、应用与恢复

顶部「上游代理 → 配置」会检测 v2rayN、Clash Verge Rev／Mihomo 和 sing-box。通常只需选软件，管理器会保留当前端口或选一个可用端口。「高级设置」可选择其他监听端口、手动填写地址或切换 Xray 内核。「测试联网」展示出口 IP、属地和延时。切换时保存配置，再应用并重启链路。

1. **保存配置**：校验端口、路由并运行 Xray `run -test`，通过后保存配置和备注。
   文件已被其他操作修改时拒绝覆盖，请关闭编辑窗口、刷新后重新编辑。
2. **应用并重启链路**：使用当前目录的 `stop-chain-new.bat` / `start-chain-new.bat` 重启链路。
   页面显示进程、监听端口及“待应用”状态。重启会短暂中断现有连接，上游代理保持运行。
3. **备份与恢复**：每次保存前在 `backups/` 备份配置、备注和 Xray 路径。恢复时也会先备份当前文件。
   文件写入失败会回滚；保存中途异常退出后，下次启动管理器会根据事务记录恢复。
   恢复文件不会重启链路，需再点击“应用并重启链路”。
4. **重启失败**：查看页面错误及 `chain-new.err.log`，或选择**修改之前**的备份恢复后重新应用。
   “应用之前”的备份保存的是当时已经编辑完成的配置，不等于此前运行的版本。

已有配置的额外字段保持原样；复杂条件路由、非本机入口及被多条规则共用的入口不在界面中编辑。
已生成的脚本保留在原位置。再次生成 Agent BAT 时，同名文件会追加编号。

## 连接测试

节点地址旁的“测试连接”图标会通过各个实际本地入口查询公网 IP。终端入口分别检查 HTTP 和 SOCKS，
普通入口检查 SOCKS。IP 节点会核对固定出口，域名节点会检查连通性并显示每种协议的实际出口。
节点 IP 下方显示各入口最近一次测试的时间、实际出口、IPIP 属地和运营商。两个协议出口相同时只显示一组地理信息。
当前浏览器在本机保留各入口的最新结果，刷新页面后仍可查看。同一入口再次测试会覆盖之前的结果。配置变更后，旧结果会标记为变更前的结果。
保存配置尚未应用时，需先应用再测试，防止把旧配置的结果显示给新配置。
状态区的“已监听”仅表示对应端口存在；实际网络情况以连接测试为准。

## 本地文件与运行

- 配置来源：`chain-new.json`。
- 界面：`proxy-manager.html`、`static/js/proxy-manager.js`、`static/css/proxy-manager.css`。
- 中英文文案：`src/messages_zh.properties`、`src/messages_en.properties`。
- Xray 路径可在上游设置中选择，保存到本机的 `chain-new.xray-path`。默认使用项目目录或 PATH 中的 `xray.exe`，最后回退到原有 v2rayN 目录中的内核。
- 修改管理器端口：`z-run-proxy-manager.bat --port 18767`。
- 服务仅监听 `127.0.0.1`；配置、凭据和备份不对公网发布，页面不加载外部资源。
  备份也包含上游认证信息，保存在项目目录中。

## 验证

```powershell
python -m unittest -v test_proxy_manager.py
node --check static/js/proxy-manager.js
```

自动测试在临时目录的副本中执行，不修改实际配置，不重启实际代理。
`test_proxy_manager_browser.py` 提供可选 CDP 浏览器联调，需要 `websocket-client`（仅测试使用）；
该脚本只允许对临时目录 `proxy-manager-browser-*` 的管理服务执行修改测试。

## English

Run `z-run-proxy-manager.bat` to open the local manager. Switch the interface language in the sidebar.
Saving validates and backs up the configuration and notes. Apply the configuration to restart Xray.
Use **Apply & restart chain** to activate changes. Restore a backup from before your edits if needed,
then apply again. Closing the manager leaves the proxy chain running.
To generate an Agent launcher, select or create an environment, then choose the desired terminal entry.
Each launcher uses the selected environment and the entry's proxy ports.


Agent BAT 按需生成到项目下的 `startWtByProxyBat` 目录，并通过父目录调用 `use-proxy-new.ps1`。

## WT 消息历史

- 点击 WT 记录右侧的消息图标查看本窗口历史。默认以聊天气泡显示，可切换到 **精简模式** 逐行展开或收起。浮窗和消息历史页首次打开时显示最近 30 条，最新消息在底部。向上滚动自动加载旧消息，日期分隔线使用本地时间。停在底部时自动跟随新消息，查看较早的记录时点击底栏的新消息提示可回到最新。当前浏览器标签页会记住各窗口的阅读位置。图片墙按最新在前显示，向下滚动加载旧图。浮窗可以拖动、缩放和固定，点击 **进入历史页** 会带上当前窗口和搜索条件。
- 侧栏的 **消息历史** 默认显示 **会话**。左侧显示窗口、最新消息、在线状态、草稿和未读数。点击一个窗口后，右侧显示连续对话。列表可以按窗口、目录或最新消息筛选。
- 在线 WT 在对话底部显示输入框，与桌面输入框共用草稿。请核对发送按钮旁的窗口标识和别名。Enter 发送，Shift+Enter 换行。Ctrl+V 粘贴截图和文件，也能点回形针选择文件。发送的是文件的绝对路径。关闭的窗口可按原目录和启动参数重新打开，草稿仍需手动发送。
- 在工作台管理的单窗格 WT 中运行 Codex、Claude Code 或 Antigravity CLI（AGY）时，两个输入框均可后台提交。按 Enter 后可以立即切换会话或应用。发送不占用剪贴板，不需要切回目标窗口。每个窗口同一时间只能提交一条，其他窗口可同时发送。Gemini 仍使用前台发送，请等提交完成再切换应用。
- 工作台分别在写入正文和提交键前校验窗口、控制台及 Agent 进程，并在本机检查终端底部的常见确认提示。请在 Agent 对话输入框可用时发送。若终端只剩 PowerShell、存在多个窗格或提示需要授权，先在 WT 中处理。检测无法覆盖所有交互提示。
- “已发提交键”表示终端已收下提交键。会话中匹配到提问或回复后，展开消息可看到“Agent 已收到”。发送失败或未确认时保留草稿，不会自动重发。请先检查 WT，避免重复提交。
- **跨窗口检索** 中左侧选择问答，右侧查看全文。聚焦列表记录后可按 ↑ 和 ↓ 切换。用窗口、Agent、发送日期和消息状态组合筛选，点击 **重置** 清除条件。消息数按提交记录统计，回复数按独立回复统计，同一轮的多条输入共用一条回复。
- 输入关键词即可搜索提问、回复、图片路径、别名和标题。用空格分隔多个关键词，可跨字段匹配。搜索忽略大小写、全半角差异，查找字母、数字或汉字时可省略空格和常见分隔符。刷新后保留筛选和浏览位置。
- 按 Enter 提交工作台输入框中的内容后，记录显示在右侧。**已发提交键** 表示系统已发送 Enter 键。选择 **需检查** 可找到未送出或未确认的记录，请先在终端核实再重发。
- 确认匹配的 Agent 最终回复显示在左侧，支持搜索、展开、复制全文、单独复制代码及引用到其他窗口。选择 **有回复** 可只看已配对的问答。长回复可先复制或引用，发送时仍有原输入框的 4000 字限制。
- 首次打开历史会在后台尝试补齐已登记 WT 窗口的旧回复。之后根据提交、回复通知和会话增量更新。关闭的 WT 记录也可以补齐，移除记录后仍能查看之前保存的内容。首次读取大型会话可能需要稍等。
- 关联依赖登记的环境和明确的会话 ID。优先使用该窗口回复回调报告的会话 ID，也能从启动参数中的明确恢复命令提取。Codex 使用当前环境的会话索引定位 JSONL，Claude Code 读取项目会话，Gemini CLI 读取当前环境的聊天记录，Antigravity CLI 读取本机已识别的会话数据库格式。各 CLI 版本可能改变格式，未知格式会跳过。
- 匹配要求同一会话、内容一致且时间相近（前后 30 秒内）。没有明确会话 ID 时，请检查回复回调或恢复参数。遇到重复输入、取消、文件不可用或无法唯一确认时，保留原消息，不猜测回复。直接在终端键入的其他对话、工具执行记录和思考内容不会导入。
- 回复支持常用 Markdown 标题、列表、引用、表格和代码块。仅为项目目录和工作台截图目录内的本地 Markdown 图片生成缩略图。不会自动加载远程图片或执行回复中的 HTML。
- **引用** 将内容填入原窗口，**引用到其他 WT 窗口** 可选择其他运行中的目标。原有草稿会保留，检查目标和内容后按 Enter 发送。星形按钮可收藏常用消息。
- 从剪贴板粘贴截图，或粘贴本地 PNG、JPEG、BMP、GIF、TIFF 文件，可在输入框预览缩略图。发送的内容包含实际路径。历史中的缩略图可点击放大，滚轮缩放，拖动平移，左右键切图，Esc 关闭。文件夹按钮在资源管理器中选中原图。通过 **图片墙** 的消息按钮可以回到图片对应的消息。
- 工作台将草稿、发送记录、匹配到的回复和缩略图保存在本机 SQLite 文件 `data/messages.db` 中，截图在粘贴时就会写入 `data/screenshots/`。自定义窗口图片会按内容去重，首次加载旧记录时自动转存到 `data/window-icons/`。这些数据均未加密，已排除在 Git 和普通配置备份之外。迁移时请先停止工作台，同时保留 `.proxy-manager-agent-windows.json` 和整个 `data/` 目录。删除 WT 记录会清除该窗口的草稿，已发送的消息仍可在全局历史中查看。确认删除消息时会清除对应的缓存缩略图。最后一条关联消息被删除时，工作台也会清除这条回复及其缩略图。原始会话、截图和其他原图会保留。原图被移动、修改或删除后仍可查看缓存缩略图，需要更新路径后才能再次使用该图。

## 任务栏和工作状态

通过快捷方式打开独立工作台。只要有终端在工作，任务栏图标上的圆环就会转动，最小化后仍然可见。橙色感叹号表示有窗口等待确认，绿色角标表示有几个窗口的回复待查看。灰色问号表示状态待核实，灰色叉号表示服务已断开。悬停可查看各项数量。

状态来自工作台提交记录、终端标题、回复回调和匹配到的会话。直接在终端中输入时，能否识别取决于对应 Agent 提供的信号。

## 窗口管理与隐私

悬停 BAT 文件名或点击窗口数量，即可查看已打开的终端。点击记录唤起对应窗口并打开输入框。鼠标在这条记录或输入框内移动时，输入框保持打开。移出两者后有 300 毫秒可以移回记录或进入输入框。铅笔用于设置别名。拖动左侧手柄可按 BAT 单独调整顺序，键盘可聚焦手柄后按上下方向键。

左侧菜单的 **最小化所有终端** 会把工作台管理的 WT 窗口收起到任务栏，会话继续运行。

浮窗的加号会用同一个 BAT 新开终端。窗口行右侧的关闭按钮需要确认。关闭后的记录保留标题、别名和最后记录的 PowerShell 目录。使用记录右侧的「打开」按钮重新打开。垃圾桶只删除工作台记录，已运行的 WT 窗口和 Agent 会话文件会保留。

点击窗口行的终端图标可编辑启动参数。填写 Agent 命令后面的部分，带空格的参数使用双引号。点击「打开」后，工作台先设置代理并验证联网，然后把保存的参数传给对应 Agent。留空时会停在上次目录的 PowerShell。已有的会话 ID 会转换成对应的恢复参数。

窗口行在标题下方显示已记录的目录和启动参数。内容过长时可悬停查看全文。Codex 恢复会话时，默认使用该会话保存的工作目录。启动参数里指定的目录或恢复设置仍按用户指定生效。

工作台仅监听本机地址。节点密码在编辑和复制时按需读取，仍保存在本地配置和备份中。联网测试会访问 IPIP、ipify 或 AWS Check IP。开启拦截浏览器后，本地日志记录完整链接，包含链接中可能出现的登录参数，可从工作台打开或清空。PowerShell 的一键修复会显示账号范围和将解除的文件限制，再由用户确认。

## License

[MIT](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md) and [security reporting](SECURITY.md).
