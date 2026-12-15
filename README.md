<p align="center">
  <img src="docs/banner.svg" width="100%" alt="及格点.agent · PassPoint.agent" />
</p>

<h2 align="center">把混乱交给智能体，把注意力留给自己。</h2>
<p align="center">
  个人备考统筹智能体框架 · 凌云天纵<br>
  <a href="README.md">简体中文</a> · <a href="README.en.md">English</a> &nbsp; / &nbsp;
  <a href="https://github.com/lingyuntianzong/passpoint.agent/releases/tag/v2.3.2-beta.1">v2.3.2-beta.1</a> · Windows x64 · <a href="LICENSE">Apache-2.0</a>
</p>

<p align="center">
  <strong>For Humans</strong> &nbsp; <a href="https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip">下载 Windows 便携版</a> · <a href="https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/SHA256SUMS">SHA256SUMS</a><br>
  <strong>For Agents</strong> &nbsp; <a href="AGENTS.md">交给 AI 助手安装</a> · <a href="skills/passpoint/SKILL.md">Agent Skill</a> · <a href="scripts/install-windows.ps1">PowerShell</a>
</p>

---

## 让 AI 负责统筹，让人专注学习。

> 我还有十天考机械原理，基础很差，每天大概能拿出三个小时，这是老师给的复习资料。

及格点.agent 在你的 Windows 电脑上运行。它做的是备考的**统筹层（Orchestration Layer）**。当你同时面对几门考试时，除了弄懂眼前这道题，你还得决定今晚先学哪一章、给它留多久、哪一门可以往后放。

从上面这句话开始，Agent 可以把考试日期、基础和时间预算记进学科档案，调用工具分析资料，画出知识点之间的先修关系，再用诊断测评找出需要补的部分。如果还有一门材料力学要考，确定性规划核心会把两门课放进同一份时间预算。今晚少学了一小时，记录实际进度后就能重新排计划。

![及格点.agent 工作台，左侧为学科项目，中间为对话，右侧为多科学习计划](docs/workbench.png)

*实机示例取自此前同一工作台的双科演示。图中每天可用 120 分钟，右侧显示重排后的第 3 版计划。*

## 快速开始

### For Humans · 下载并运行

1. 下载 [Windows 10/11 x64 便携版](https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip) 和 [SHA256SUMS](https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/SHA256SUMS)。包内含 Python 3.13.17 和运行依赖，无需另配开发环境。
2. 在下载目录打开 PowerShell，运行下面的命令。将结果与清单中 **Windows-x64.zip** 那一行逐字核对。不一致时请停止。

```powershell
Get-FileHash -Algorithm SHA256 .\PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip
```

3. 完整解压到可写的新目录，双击便携版根目录的 `Start-PassPoint.cmd`。保持窗口开启。若浏览器未自动打开，访问启动窗口显示的本机地址。
4. 阅读使用说明，同意后进入[模型设置](docs/onboarding.png)。亲自填写接口地址、模型名和密钥，点击「测试连接并进入工作台」。

如果根目录里看到的是 `Start-PassPoint-Agent.cmd`，你下载的是**源码**。想直接运行，请下载上面的 Windows x64 便携包。想从源码启动，请按下文「从源码运行」准备环境。

<details>
<summary>第一次配置模型？展开查看填写方法、费用和连接排查</summary>

选择提供 OpenAI 兼容 **Chat Completions** 接口的服务，确认所选模型支持流式输出和工具调用。先查看服务商的数据政策和计费规则，再从其 API 文档和控制台找到以下三项。

- **Base URL** 是 API 基础地址。复制服务商给出的完整前缀，按文档保留 `/v1` 等路径。应用会自动补齐 `/chat/completions`，请勿填写聊天网页地址。
- **Model Name** 是账号有权调用的模型 ID，按控制台原样填写。
- **API Key** 是在服务商控制台生成的访问密钥。核对接口域名后，只在本机设置页输入。不要发给助手，也不要放进截图或 Issue。若已泄露，请立即在控制台撤销并换新。

**连接与费用**　测试会向所填地址发送一次简短的真实请求，可能计费。通过后应用会加密保存密钥。测试只确认基本对话接口可用。若按每百万 token 分别计价，单次费用约为 `（输入 token 数 × 输入单价 + 输出 token 数 × 输出单价）÷ 1,000,000`。一次对话可能多次调用模型，实际费用以服务商账单为准。

**连接失败**　401 查密钥，402 查余额，403 查模型权限，404 查地址路径和模型 ID。超时时检查网络和代理。若提示缺少 `choices` 或返回非 JSON 内容，请确认使用的是 Chat Completions 接口。

</details>

### For Agents · 复制给你的助手

```text
请阅读 https://github.com/lingyuntianzong/passpoint.agent 的项目说明，根据我的操作系统选择适合的安装方式，帮助我下载、校验并运行及格点.agent。
```

具备本机执行权限的助手可以从 [AGENTS.md](AGENTS.md) 开始，或独立获取 [SKILL.md](https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/skills/passpoint/SKILL.md)。[安装脚本](scripts/install-windows.ps1) 按版本下载并核验，安装到独立目录，启动后检查本地页面。使用说明和密钥由你本人处理。

## 一份计划怎样跟着你走

- **建档与统筹**　用自然语言描述目标、日期和基础。每个学科可保留多段对话，多场考试共享每天可用的分钟数。
- **资料与知识地图**　导入 PDF、DOCX、TXT、Markdown、CSV 或 JSON。点开地图节点查看学习内容和先修关系。通用参考与个人资料分开标记。纯扫描 PDF 请先转成可提取的文字。
- **诊断与重排**　用测评区分实测薄弱点、自我判断和未知项。计划可根据作答和打卡记录重算，保留历史版本供回看。
- **工作台与长期记忆**　Agent 可以调出地图、计划或测评，你可以手动切换、锁定面板。学科档案和学习记忆留在本机，下一次可以从上次的进度继续。

## 设计与数据边界

**自然语言是入口，工具调用是行动，确定性算法是骨架，长期记忆是连续性。**

模型负责理解意图、组织资料和选择工具。代码负责分配分钟、约束日期、记录任务和保存状态。你可以核对资料来源、修正计划，也可以更换兼容的模型服务。

便携版将 SQLite 数据库、记忆和配置保存在解压目录的 `data/`，Windows 使用 DPAPI 加密保存界面录入的密钥。更新前请关闭旧版，备份整个 `data/`，将新版装到另一目录。安装脚本不会迁移学习记录。更换电脑或 Windows 账户后可能需要重新填写密钥。

**本地保存不代表本地推理。** 使用云端模型时，对话、相关学情、记忆和资料摘要可能发送给你选择的服务商。联网检索也会发出查询。请先确认资料可以分享，并查看供应商的数据处理政策。

<details>
<summary>从源码运行 · Windows x64</summary>

源码推荐使用 Python 3.14，本版回归测试使用 3.14.4。在源码根目录打开 PowerShell，确认 `python --version` 显示预期版本后执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Start-PassPoint-Agent.cmd
```

以后可直接双击根目录的 `Start-PassPoint-Agent.cmd`。它优先使用项目的 `.venv`，默认数据目录为 `.astrometric/`。`packaging/windows/` 下的脚本供便携版打包使用。

</details>

## Beta 验证与反馈

- **离线**　Windows x64、Python 3.14.4 源码回归共 175 项，174 项通过，1 项因缺少受限 PDF 样本跳过。便携版已验证全新目录启动和首次设置页面。
- **模拟模型**　本地模拟服务覆盖连接校验、流式对话、文本导入、凭据加密和重启恢复。
- **真实模型**　此发行包未重新进行真实模型端到端验证。工具调用与流式响应取决于具体接口，无法保证所有供应商兼容。请复核关键结论，计划不保证考试成绩。

请在 [Issues](https://github.com/lingyuntianzong/passpoint.agent/issues) 附上版本、系统和复现步骤，移除密钥、私人对话及试卷。[版本说明](RELEASE_NOTES.md) · [源码许可 Apache-2.0](LICENSE) · [品牌素材声明](NOTICE) · [第三方组件](THIRD_PARTY.md)

## 既服务于人类，也服务于 Agent。

*Built for humans. Ready for agents.*

- **Agent-Friendly · Windows Beta**　助手可以从仓库首页发现安装入口，校验、解压、启动并检查本机服务。
- **Agent-Callable · 规划中**　希望通过 CLI、API 或 MCP 让其他助手直接调用备考能力。
- **Agent-Native · 长期方向**　让备考统筹融入日常使用的个人 AI 助手。

### 写在最后

在力学里，让一个静止的物体开始滑动，往往比让它保持匀速运动需要更大的力。

期末备考也是如此。

很多时候，击垮一个大学生的往往并不是书里的某道推导题，而是打开书之前的那段空白——十二份命名混乱的 PDF，三门挤在同一周的考试，还有怎么算都觉得不够用的十天。

我们的「及格点.agent」，想要成为的便是推动你开始的助力。

它不能替你记住公式，不能替你走进考场，也不会向你许诺一个必然高分的结局。它唯一认真在做的事，是在你对着屏幕发呆的那个晚上，帮你把散落的资料收拢，把模糊的焦虑拆成确定的任务，把“不知道怎么办”翻译成“今晚先看这一节”。

至于及格点在哪里，由你来定。它可以是六十，可以是复试线，也可以只是今天晚上，你终于翻开了第一页。

—— 凌云天纵

<img src="docs/lingyuntianzong.png" alt="凌云天纵" width="48" />
