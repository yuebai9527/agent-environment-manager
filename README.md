# Agent环境管理器

在 Windows 上集中管理 Codex、Claude Code、Antigravity 和 Gemini CLI。每个终端都绑定一个经验证的 SOCKS 节点，可以使用内置分屏终端或独立 Windows Terminal。

## 把这句话交给 AI 安装

复制给有本机操作权限的 Agent。节点密码请在本机工作台填写。

```text
请阅读 https://github.com/yuebai9527/agent-environment-manager/blob/main/INSTALL_FOR_AI.md ，按文档安装并启动最新稳定版 Agent环境管理器，保留已有账号和配置，帮我把当前 Agent 和项目带到接入引导中，不中断当前任务。
```

查看 [AI 安装步骤](INSTALL_FOR_AI.md) 或 [下载发行版](https://github.com/yuebai9527/agent-environment-manager/releases/latest)。

## 快速开始

1. 在 Windows 上准备 Python 3.11 或更高版本、Chrome 和要使用的 Agent CLI。独立窗口与导出的 BAT 需要 Windows Terminal。可用 `python install_manager.py` 检查依赖，缺少 Xray 时可用 `python install_manager.py --install-xray` 安装。
2. 将发行 ZIP 解压到可写目录，双击 `z-run-proxy-manager.bat`。后台就绪后，Google Chrome 会打开独立的工作台窗口，地址仍是 `http://127.0.0.1:18765/`。如果有多个 Chrome 配置文件，可以使用 `--chrome-profile "Profile 1"` 指定原工作台使用的配置文件。
3. 在「从零开始使用」与「接入已有 Agent」中选一个。粘贴 `地址:端口:账号:密码`，无认证可填 `地址:端口`。核对连接方式，保存、应用并验证两个端口。直接连接 SOCKS 节点仍需要节点账号或可用的免认证节点。
4. 新用户选择 Agent 和环境父目录。已有用户可以勾选本机环境、指定其他目录或导入旧 BAT。选择工作目录或历史会话，确认后进入内置终端。需要登录时按终端指引完成授权。关闭引导后可以在「系统设置」中重新进入。

![选择新建环境或接入已有 Agent](help/screenshots/first-use.png)

**继续已有对话**　进入「新建终端 → 从历史会话恢复」。工作台按所选环境在本机读取最近的会话元数据，支持 Codex、Claude Code 和可识别的 agy 数据库。选定会话时显示实际启动命令。找不到可靠记录时可启动新对话。原进程仍在运行或无法核实状态时，先完成原任务并正常退出，再重新检测。不会自动附带额外授权参数。

**导出启动 BAT**　在终端列表右键记录或打开「更多操作 → 导出 BAT」。核对节点、环境、工作目录、启动参数和保存路径。确认后，工作台在 `startWtByProxyBat` 下新建文件，同名自动加序号。脚本依赖相邻的工作台文件，可在管理器关闭时从 Windows Terminal 启动。节点或端口改变后请重新导出。脚本含工作路径和已保存参数，编码可逆，请勿分享含密钥的脚本。

管理器使用 Python 标准库。原生输入框需要 Python 安装中的 Tcl/Tk 组件。

升级前先备份旧目录。关闭旧工作台，将新版本源码覆盖到旧目录后重新启动。保留 `chain-new.json`、`chain-new.xray-path`、本地记录、备份和生成脚本目录。首次迁移前会将原始终端记录备份到 `data/terminal-records-before-direct-*.json`。若需退回旧版，请先关闭工作台、备份最新记录，再将迁移前的备份恢复为 `.proxy-manager-agent-windows.json`，并恢复相应版本的程序文件。

节点排序和测试结果保存在项目目录的 `node-display.json`，同一台电脑上的不同浏览器共享这份数据。升级后先用原来使用的浏览器打开工作台，自动导入原有排序和测试记录。其他浏览器首次打开时可补充更近的测试结果，保留已导入的排序。国旗根据测试记录里的出口属地显示。

再次打开启动快捷方式会唤回已有的 Chrome 工作台窗口。关闭窗口后，后台继续运行。后台进程异常退出时，启动器会自动重启并逐步延长重试间隔，最长等待 60 秒。服务正常启动后，连续 6 次健康检查失败还会额外复查一次，确认仍无响应才会重启。已开的页面会自动重连。在侧栏选择 **停止工作台后台** 可以主动停止，Xray 和已打开的 Agent 终端继续运行。项目目录中的 `.proxy-manager-18765.log` 记录启动和恢复情况，`.proxy-manager-18765-backend.log` 记录后台进程的输出。

### 后台连接与卡顿诊断

- 页面等待后台超过 2.5 秒时会显示响应较慢。首次连接检查失败后会自动重试，连续失败时显示正在重连。只有主动停止后台才会提示已停止。同一个后台恢复响应时会保留当前页面，无需手动刷新。
- 工作台优先调用 Windows 本机接口查询监听端口和 Xray 状态，无法读取时回退到 PowerShell。页面在 1 秒内的重复刷新可共用一次查询结果。测试连接、应用链路和打开上游程序会重新核实运行状态。
- 默认端口下，`.proxy-manager-18765.log` 记录健康检查的超时阶段和恢复时间。`.proxy-manager-18765-diagnostics.log` 记录耗时达到 500 毫秒的请求。窗口事件流保持长连接，正常连接时长不计入慢请求。
- 守护程序发现超时会通过本机事件通知后台采集线程调用栈。后台也会检查主循环和关键接口的延迟。两次采集至少间隔 5 秒。若进程彻底失去响应，可能无法写出调用栈。诊断日志仅记录接口类别、时间、进程和线程编号、代码文件名、行号及函数名，不记录请求参数、令牌或消息正文。日志达到约 2 MB 后轮换，额外保留上一份。

## 工作台截图

![节点、出口与终端使用情况](help/screenshots/overview.png)

<details>
<summary>查看 v0.4 的外部 WT 和原有环境管理示例</summary>

示例均使用演示数据。v0.5 可在面板内启动终端，旧版本的脚本列表已由终端记录取代。

![旧版工作台和 Codex TUI](help/screenshots/readme-nodes.png)
![旧版 Claude Code、Codex 和 Antigravity 环境列表](help/screenshots/readme-environments.png)

</details>

## 节点与入口

- **SOCKS 节点**：查看、修改、删除现有上游节点。支持手动填写 IP 或域名，也可以在快速导入中粘贴 `HOST:PORT:USER:PWD`，例如 `socks.example.com:1080:user:password`。代理密码使用关闭自动填充的普通文本框。
  IPv6 使用 `[IP]:PORT:USER:PWD`，密码可以包含冒号；无需认证时用户名和密码同时留空。
- **节点备注**：点 IP 旁的 **编辑备注** 图标单独保存。鼠标悬停时会显示操作名称。备注保存在本地 `node-notes.json` 中，支持搜索和备份恢复。
- **本地地址与端口**：新增节点时自动分配一个 SOCKS5 端口和一个 HTTP 端口，其他软件可直接使用这组端口。
- **旧入口**：在 **本地地址与端口** 列点击缺失协议旁的加号。本机免认证的 SOCKS5 可直接补一个 HTTP 端口。其他旧入口可另建一组本机端口。
- **编辑或删除节点** 会更新 `chain-new.json` 中的节点、入口和路由。端口调整后先应用链路，再重新打开终端。删除节点或端口前，请确认相关终端不再需要该入口。
- **自动分配端口**：跳过配置中已使用和本机已占用的端口。需要修改某个端口时，点该端口旁的铅笔图标。

出口国旗由 IPIP 返回的属地判断，图片来自 [Flagpedia](https://flagpedia.net/download/images)。第三方素材见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

终端启动时由 `use-proxy-new.ps1` 设置代理，验证 HTTP、SOCKS 和实际出口，并显示 IP 和属地信息。

## Agent 环境和终端启动

1. 在 **Agent 环境** 页点 **新建环境**，选择厂商和父目录。默认父目录是 `%LOCALAPPDATA%\AgentEnvironmentManager\agent-profiles`，可通过 Windows 文件夹选择器更换。工作台会预览并创建符合命名规则的子目录。
2. 点 **登记已有环境**，可选本机环境目录或导入 Agent BAT。工作台根据原生配置识别厂商，确认时再次校验。导入 BAT 只登记环境目录，IP 和端口不参与登记。
3. 进入 **终端工作台 → 新建终端**。选择节点、环境和工作目录。目录不存在时先核对预览中的新目录，确认打开时才创建。头像和别名可留空，之后可以修改。
4. 选择 **在面板内打开** 或 **在独立 WT 中打开**。同一个环境可以搭配不同节点，登录信息仍由该环境共享。需要分开登录时，请创建独立环境。
5. 点击环境名可打开目录。**移除记录** 只取消登记，保留目录、登录凭据和旧文件。关联终端可能无法再次打开。

Antigravity CLI（`agy`）归入「Windows 当前环境」。环境页显示当前 Windows 用户的默认配置目录 `%USERPROFILE%\.gemini\antigravity-cli`，可直接打开该目录。打开终端、确认代理校验通过后运行 `agy`。配置和登录仍由 Antigravity 管理。[Google Antigravity CLI 配置文档](https://antigravity.google/docs/cli/using/)

实验性功能 **Antigravity ACP（独立登录）** 可为每个账号创建独立目录，默认预填 `agy-1`。打开终端，在代理验证通过后运行 `agy-acp-login`。登录凭据由 agy 保存在该目录的 `antigravity-acp\antigravity-oauth-token`。普通 `agy` 仍使用它原来的登录环境。Windows 版以 `agy 1.5.25` 为兼容基线。该模式依赖未公开参数，升级 agy 后请重新验证。

| Agent | 官方环境变量 | 自动准备的内容 |
| --- | --- | --- |
| Claude Code | `CLAUDE_CONFIG_DIR` | 独立配置目录，`settings.json` 指定 `forceLoginMethod: claudeai` |
| Codex | `CODEX_HOME` | 独立目录，`config.toml` 指定 `cli_auth_credentials_store = "file"` 和 `forced_login_method = "chatgpt"` |
| Gemini CLI | `GEMINI_CLI_HOME` | 独立根目录及 `.gemini`，`settings.json` 指定 Google OAuth 登录并排除项目环境中的认证变量 |

打开终端后，检查显示的环境目录和代理验证结果，确认通过后执行 `claude`、`codex` 或 `gemini`。
窗口用青色打印 Agent 名称、环境变量名和解码后的完整路径，与绿色的 Proxy 信息区分；Gemini 还会打印实际的 `.gemini` 目录，例如：

```text
Agent: Codex / CODEX_HOME=D:\123
```
首次使用时登录目标账号。隔离环境使用 `-NoProfile`，避免 PowerShell 配置重新注入其他账号的密钥。
**新登记的原生环境** 沿用原有配置和进程可继承的认证变量。不会额外安装通知 Hook，部分依赖 Hook 的提醒可能不可用。仅在原终端临时设置的变量及自定义 PowerShell 启动函数需要另行配置。老版本已登记的环境保持原启动规则。

**新建的隔离环境** 会清理所选 Agent 的继承认证变量，并提供同名 `claude` / `codex` / `gemini` 命令。

- Claude：固定独立配置目录，只加载 user 设置，避免项目设置带入 API Key 或 credential helper。
- Codex：每次调用都指定文件凭据、ChatGPT 登录和 OpenAI provider，凭据写入该 profile 的 `auth.json`。
- Gemini：清理 API Key、云平台认证与共享存储选择，使用独立 `.gemini/oauth_creds.json`。
  如果切换到含认证覆盖的项目（如 `.env` 中的 `GEMINI_API_KEY` 或项目 auth 设置），会明确报错，不使用那个身份，也不修改项目。

已有系统凭据、全局环境、浏览器登录和其他终端均不更改。组织强制策略仍适用；
这是登录配置隔离，不是 Windows 用户或文件访问权限隔离。首次浏览器授权时仍须确认所选账号。

工作台把已登记的环境保存到 `agent-environments.json`，登录凭据保留在各 Agent 目录。升级时会自动迁移能确认来源和配置的旧终端记录，保留旧 BAT 文件。自定义或关联不明确的旧记录仍依赖原文件。
WT 窗口记录的改名弹窗可搜索并翻页浏览内置的 Unicode Emoji 18.0 标识，也可选择图片作为标识。图片按 emoji 的尺寸等比例显示，每条记录保存其中一种标识。选好后点击保存才会更换或清空，标识显示在记录左侧、输入框标题旁和发送提示上，并随该条记录保留和恢复。
首次进入默认显示 **终端工作台**。可按任务状态、节点、厂商和环境筛选，右键置顶常用记录。在节点页或环境页点击终端数量可直接筛选相关记录，点击加号可以预选对应节点或环境。

通过终端记录的会话详情可以打开工作目录和环境目录。

如果已登记的环境目录移动了，请在 **Agent 环境** 中重新定位并确认是原账号。工作台检查厂商、备份数据并清空旧启动参数，保留关联终端。

从工作台新开的 Codex、Claude Code、Gemini CLI 和新版 Antigravity CLI 终端会登记本地回复回调。后台窗口回复完成时，会弹出提示并在记录上标记「有回复」。点击提示、记录标记或侧栏未读按钮可查看对应终端。现有的 Agent 会话可在下一次从工作台打开后使用这项功能。Codex 若要求审核，可在 `/hooks` 审核工作台的回复回调。
在 **系统设置** 中选择 **设置终端** 可以查看并更换 Windows Terminal 程序。选择节点和环境打开终端不会改写 `chain-new.json`，无需为此重启 Xray。

官方说明：[Claude Code](https://code.claude.com/docs/en/env-vars#claude_config_dir)、
[Codex](https://developers.openai.com/codex/config-advanced/#config-and-state-locations)、
[Gemini CLI](https://geminicli.com/docs/reference/configuration/#environment-variables)。

更新前先确认所有 Agent 任务都已结束。**系统设置** 中可停止工作台后台，随后重新运行 `z-run-proxy-manager.bat` 并刷新。停止后台或应用并重启代理链时，如有任务运行、等待确认或状态不明，工作台会等待。等待期间可取消，刷新页面也会撤销尚未执行的等待。

打开终端时，工作台会运行 PowerShell 脚本来配置代理和 Agent 环境。如果提示“禁止运行脚本”或“无法加载文件”，请到 **系统设置 → 终端启动权限** 检查。检查不会修改设置。若侧栏提示 **终端启动可能受限**，点击即可查看原因。修复前请核对受影响的 Windows 账号和文件，确认脚本来源可信。需要管理员处理时，展开 **查看检查详情** 获取账号和策略名称。

## 终端工作台

打开 **终端工作台**，点击 **新建终端**，选择节点、环境和工作目录。面板内终端使用 Windows ConPTY 启动 PowerShell。等待代理检查通过后，输入 `codex`、`claude` 或 `agy`。也可以在独立的 Windows Terminal 中打开。

- **切换与分屏**　点标签、左侧会话或窗格切换输入目标。输入前核对底部蓝色栏的头像和名称。切换时，目标窗格中央会短暂显示头像和名称，开始输入即淡出。可选单窗、左右、上下或四宫格。拖动分隔线调整比例，双击分隔线复位。双击底部栏可以放大或还原。
- **打开链接**　悬停查看目标，左键单击网页或本机绝对路径。含空格的路径可用引号包住。支持在 Chrome 或 Edge 预览 HTML、图片、PDF 和常见视频，文本及常见源码使用记事本。其他文件只在资源管理器中选中，不运行。按住 Shift 拖动可以选字。
- **键盘与鼠标**　Alt+数字或 Alt+方向键切换窗格。Alt+Shift+方向键调整比例。Ctrl+Shift+D 使用相同节点和环境新开终端。Ctrl+滚轮调字号，Ctrl+0 复位。Ctrl+Shift+F 在当前终端查找。F11 切换专注视图。
- **复制与粘贴**　选中文本后按 Ctrl+C 或右键复制。未选中文本时 Ctrl+C 发送中断，右键粘贴。应用接管鼠标时，右键交给应用处理。按 Shift+右键可将选区复制为单行，没有选区时粘贴。Ctrl+V 可粘贴文字、文件或截图，文件和截图会插入路径。粘贴多行前请核对命令。
- **会话列表**　按运行中、已关闭筛选，支持跨节点拖动排序。深蓝底表示选中，头像光圈标识状态。移到记录上点右上角的 ⓘ，可以打开工作目录和环境目录，直接编辑节点备注与环境备注。
- **新建终端**　节点选项中的国旗和属地取自已有的出口测试结果。只有同时具备 SOCKS 和 HTTP 端口的节点才能用于终端。
- **按键与回看**　实时终端分别传递每次 Esc 和带修饰键的 Enter。点窗格底部栏的时钟可回看已确认关联的 Codex、Claude Code、Gemini CLI 和 agy 对话。按 Esc 退出只读回看。
- **独立 WT**　运行中的窗口保留原进程，点击左侧记录可切到原窗口。切换到「已关闭」可以在面板或独立 WT 中恢复会话。恢复前请核对目录和参数，无参数时停在 PowerShell。直接在终端中输入的内容不写入工作台消息历史。
- **重连与结束**　切换页面、刷新、关闭浏览器或重启工作台后台都不会结束内置终端。独立的本地终端进程在内存中保留最近输出，早期输出过长时会被截断。点击窗格右上角 × 并确认才会结束该终端和其中的程序。注销 Windows、重启电脑或终端进程异常退出会中断会话。

内置终端需要 Windows 10 1809 或更高版本。字体和前端组件随项目提供，无需安装 Node.js 或额外字体。

## 保存、应用与恢复

顶部「上游代理 → 配置」会检测 v2rayN、Clash Verge Rev／Mihomo 和 sing-box。通常只需选软件，管理器会保留当前端口或选一个可用端口。「高级设置」可选择其他监听端口、手动填写地址或切换 Xray 内核。「测试联网」展示出口 IP、属地和延时。切换时保存配置，再应用并重启链路。

1. **保存配置**：校验端口、路由并运行 Xray `run -test`，通过后保存配置和备注。
   文件已被其他操作修改时拒绝覆盖，请关闭编辑窗口、刷新后重新编辑。
2. **应用并重启链路**：使用当前目录的 `stop-chain-new.bat` / `start-chain-new.bat` 重启链路。
   页面显示进程、监听端口及“待应用”状态。重启会短暂中断现有连接，上游代理保持运行。
3. **数据与备份**：恢复代理配置和恢复工作台数据是两个独立操作。后者在 `data/snapshots/` 保存环境登记、终端记录、头像、节点显示数据和消息库。恢复前请关闭所有终端。备份含私密数据，请妥善保管，迁移还需复制 Agent 目录、原图和项目文件。
   文件写入失败会回滚；保存中途异常退出后，下次启动管理器会根据事务记录恢复。
   恢复文件不会重启链路，需再点击“应用并重启链路”。
4. **重启失败**：查看页面错误及 `chain-new.err.log`，或选择**修改之前**的备份恢复后重新应用。
   “应用之前”的备份保存的是当时已经编辑完成的配置，不等于此前运行的版本。

已有配置的额外字段保持原样；复杂条件路由、非本机入口及被多条规则共用的入口不在界面中编辑。
旧版 BAT 保留在原位置，端口变更不会更新这些文件。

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
python -m unittest -v test_proxy_manager.py test_onboarding.py
node --check static/js/onboarding.js
node --check static/js/terminals.js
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
Create or register a profile, then select **New terminal** in the terminal workspace.
Choose a node, an environment and a project folder. Open the terminal in the panel or in Windows Terminal.
Existing BAT exports are kept for compatibility. Custom launchers may still need their original files.

## 旧版启动文件

终端启动时自动准备临时启动文件，无需手动生成 BAT。自定义旧记录仍可能依赖原文件。

## 消息历史

- 进入 **消息历史**，最新消息在底部，向上滚动加载旧消息。可在精简模式下展开单条消息。
- 侧栏的 **消息历史** 默认显示 **会话**。左侧显示窗口、最新消息、在线状态、草稿和未读数。点击一个窗口后，右侧显示连续对话。列表可以按窗口、目录或最新消息筛选。
- 在对话底部核对终端，Enter 发送，Shift+Enter 换行。终端关闭后，可先核对节点、环境和目录，再在面板内重新打开。
- 可向面板内终端和单窗格 WT 中的 Codex、Claude Code、Antigravity CLI 发送消息。旧版面板终端需要等任务结束后重新打开才能使用。工作台也会同步可确认归属的面板内对话。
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
- **引用** 将内容填入原窗口，**跨终端引用** 可选择其他运行中的目标。原有草稿会保留，检查目标和内容后按 Enter 发送。星形按钮可收藏常用消息。
- 从剪贴板粘贴截图，或粘贴本地 PNG、JPEG、BMP、GIF、TIFF 文件，可在输入框预览缩略图。发送的内容包含实际路径。历史中的缩略图可点击放大，滚轮缩放，拖动平移，左右键切图，Esc 关闭。文件夹按钮在资源管理器中选中原图。通过 **图片墙** 的消息按钮可以回到图片对应的消息。
- 工作台将草稿、发送记录、匹配到的回复和缩略图保存在本机 SQLite 文件 `data/messages.db` 中，截图在粘贴时就会写入 `data/screenshots/`。自定义窗口图片会按内容去重，首次加载旧记录时自动转存到 `data/window-icons/`。这些数据均未加密，已排除在 Git 和普通配置备份之外。迁移时请先停止工作台，同时保留 `.proxy-manager-agent-windows.json` 和整个 `data/` 目录。删除 WT 记录会清除该窗口的草稿，已发送的消息仍可在全局历史中查看。确认删除消息时会清除对应的缓存缩略图。最后一条关联消息被删除时，工作台也会清除这条回复及其缩略图。原始会话、截图和其他原图会保留。原图被移动、修改或删除后仍可查看缓存缩略图，需要更新路径后才能再次使用该图。

## 窗口管理与隐私

在终端工作台管理面板内终端和独立 WT。关闭后记录保留标题、别名和最后记录的 PowerShell 目录。选择「已关闭」中的记录并核对打开方式。删除记录不会删除 Agent 会话文件。

点击窗口行的终端图标可编辑启动参数。填写 Agent 命令后面的部分，带空格的参数使用双引号。点击「打开」后，工作台先设置代理并验证联网，然后把保存的参数传给对应 Agent。留空时会停在上次目录的 PowerShell。已有的会话 ID 会转换成对应的恢复参数。

窗口行在标题下方显示已记录的目录和启动参数。内容过长时可悬停查看全文。Codex 恢复会话时，默认使用该会话保存的工作目录。启动参数里指定的目录或恢复设置仍按用户指定生效。

工作台仅监听本机地址。节点密码在编辑和复制时按需读取，仍保存在本地配置和备份中。联网测试会访问 IPIP、ipify 或 AWS Check IP。开启拦截浏览器后，本地日志记录完整链接，包含链接中可能出现的登录参数，可从工作台打开或清空。PowerShell 的一键修复会显示账号范围和将解除的文件限制，再由用户确认。

## 联系作者

[@yuebai9527](https://github.com/yuebai9527) · [提交反馈](https://github.com/yuebai9527/agent-environment-manager/issues) · [邮件](mailto:yuebai9527@gmail.com)

## License

[MIT](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md) and [security reporting](SECURITY.md).
