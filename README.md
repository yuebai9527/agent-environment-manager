# Agent环境管理器

工作台侧栏的「使用帮助」包含关键名词、操作步骤和界面截图。

## 快速开始

1. 在 Windows 上安装 Python 3.11 或更高版本、Windows Terminal，以及 Xray。需要使用哪个 Agent，就单独安装它的 CLI。
2. 将发行 ZIP 解压到可写目录，双击 `z-run-proxy-manager.bat`。浏览器会打开 `http://127.0.0.1:18765/`。
3. 首次运行会创建空配置。工作台会提示选择 `xray.exe`。工作台目录或 PATH 中的 Xray 会自动预填。可直接连接 SOCKS 节点，也可选择已有的本地 SOCKS5 上游。
4. 添加 SOCKS 节点，保存并应用链路，测试本地端口。然后在「Agent 环境」中创建或登记环境，按所需节点生成 BAT。

管理器使用 Python 标准库。关闭管理窗口会退出管理服务，已运行的 Xray 会继续运行。

升级前先备份旧目录。关闭旧工作台，将新版本源码覆盖到旧目录后重新启动。保留 `chain-new.json`、`chain-new.xray-path`、本地记录、备份和生成脚本目录。回退时恢复上一个版本的程序文件。

## 界面截图

示例使用文档专用 IP、演示目录和占位会话 ID。

**SOCKS 节点**页显示本地端口、连接测试结果、关联环境和启动脚本。

[![SOCKS 节点列表，包含出口和端口的检测结果](help/screenshots/readme-nodes.png)](help/screenshots/readme-nodes.png)

**Agent 环境**页集中管理配置目录，并可为同一环境生成多个节点的 BAT。

[![Agent 环境列表，显示目录和已生成的脚本](help/screenshots/readme-environments.png)](help/screenshots/readme-environments.png)

**Windows Terminal 浮窗**区分前台、后台和已关闭的记录，并展示窗口别名、工作目录和启动参数。

[![Windows Terminal 浮窗，包含前台、后台和已关闭的记录](help/screenshots/readme-terminal-windows.png)](help/screenshots/readme-terminal-windows.png)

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

## 窗口管理与隐私

悬停 BAT 文件名或点击窗口数量，即可查看已打开的终端。点击记录唤起对应窗口，铅笔用于设置别名。拖动左侧手柄可按 BAT 单独调整顺序，键盘可聚焦手柄后按上下方向键。

左侧菜单的 **最小化所有终端** 会把工作台管理的 WT 窗口收起到任务栏，会话继续运行。

浮窗的加号会用同一个 BAT 新开终端。窗口行右侧的关闭按钮需要确认。关闭后的记录保留标题、别名和最后记录的 PowerShell 目录。使用记录右侧的「打开」按钮重新打开。垃圾桶只删除工作台记录，已运行的 WT 窗口和 Agent 会话文件会保留。

点击窗口行的终端图标可编辑启动参数。填写 Agent 命令后面的部分，带空格的参数使用双引号。点击「打开」后，工作台先设置代理并验证联网，然后把保存的参数传给对应 Agent。留空时会停在上次目录的 PowerShell。已有的会话 ID 会转换成对应的恢复参数。

窗口行在标题下方显示已记录的目录和启动参数。内容过长时可悬停查看全文。Codex 恢复会话时，默认使用该会话保存的工作目录。启动参数里指定的目录或恢复设置仍按用户指定生效。

工作台仅监听本机地址。节点密码在编辑和复制时按需读取，仍保存在本地配置和备份中。联网测试会访问 IPIP、ipify 或 AWS Check IP。开启拦截浏览器后，本地日志记录完整链接，包含链接中可能出现的登录参数，可从工作台打开或清空。PowerShell 的一键修复会显示账号范围和将解除的文件限制，再由用户确认。

## License

[MIT](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md) and [security reporting](SECURITY.md).
