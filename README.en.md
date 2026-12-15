<p align="center">
  <img src="docs/banner.svg" width="100%" alt="及格点.agent · PassPoint.agent" />
</p>

<h2 align="center">Hand the chaos to the agent. Keep the focus for yourself.</h2>
<p align="center">
  Personal Exam Preparation Orchestration Agent · by 凌云天纵<br>
  <a href="README.md">简体中文</a> · <a href="README.en.md">English</a> &nbsp; / &nbsp;
  <a href="https://github.com/lingyuntianzong/passpoint.agent/releases/tag/v2.3.2-beta.1">v2.3.2-beta.1</a> · Windows x64 · <a href="LICENSE">Apache-2.0</a>
</p>

<p align="center">
  <strong>For Humans</strong> &nbsp; <a href="https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip">Download portable ZIP</a> · <a href="https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/SHA256SUMS">SHA256SUMS</a><br>
  <strong>For Agents</strong> &nbsp; <a href="AGENTS.md">Install with your AI assistant</a> · <a href="skills/passpoint/SKILL.md">Agent Skill</a> · <a href="scripts/install-windows.ps1">PowerShell</a>
</p>

---

## Let AI coordinate the work. Give yourself room to learn.

> My Theory of Machines exam is in ten days. My foundations are shaky, and I have about three hours a day. Here are the review materials my instructor gave us.

PassPoint.agent runs on your Windows PC. It handles the **orchestration layer** of exam preparation. When several exams fall in the same week, understanding a difficult problem is only part of the work. You also have to decide which chapter to open tonight, how long to spend on it and what can wait.

From a message like the one above, the agent can record your exam date, starting point and available time, use tools to organize your materials, map prerequisites and offer a diagnostic quiz. Add a Mechanics of Materials exam and the deterministic planner fits both subjects into the same daily budget. Lost an hour tonight? Log what you did and recalculate the plan.

![The PassPoint workspace with subject projects on the left, chat in the center and a shared study plan on the right](docs/workbench.png)

*An earlier live demonstration of the same workspace, in Chinese. The two subjects share 120 minutes a day. The right panel shows the third revision of the plan.*

## Quick start

### For Humans · Download and run

1. Download the [Windows 10/11 x64 portable ZIP](https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip) and [SHA256SUMS](https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/SHA256SUMS). Python 3.13.17 and runtime dependencies are included.
2. Open PowerShell in your downloads folder. Compare the result below with the **Windows-x64.zip** entry in the manifest. Stop if they differ.

```powershell
Get-FileHash -Algorithm SHA256 .\PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip
```

3. Extract the entire ZIP to a new writable folder. Double-click `Start-PassPoint.cmd` in the **portable** folder and keep the window open. If your browser does not open, visit the local address printed in the window.
4. Read the usage notice. If you agree, proceed to [model setup](docs/onboarding.png). Enter the base URL, model ID and key yourself, then select **测试连接并进入工作台** (Test connection and enter workspace).

If you see `Start-PassPoint-Agent.cmd` at the top level, you have the **source code**. Download the Windows x64 portable ZIP above or follow “Run from source” below.

<details>
<summary>First model setup · Fields, costs and troubleshooting</summary>

Choose a service with an OpenAI-compatible **Chat Completions** endpoint. Check that your model supports streaming and tool calls. Review the provider's data policy and pricing, then look up these three fields in its API documentation and dashboard.

- **Base URL** is the API root. Keep any required path such as `/v1`. The app adds `/chat/completions` if needed. Avoid pasting the URL of a chat website.
- **Model Name** is the exact model ID your account can access. Copy it from the dashboard.
- **API Key** is a secret you generate in the provider's dashboard. Check the endpoint domain before entering it in the local settings page. Keep it out of assistant chats, screenshots and issues. Revoke and replace exposed keys immediately.

**Connection and cost** — The test sends a short, potentially billable request to the endpoint you entered. On success, the app encrypts and saves the key. The test checks basic chat connectivity only. For rates per million tokens, estimate each request as `(input tokens × input rate + output tokens × output rate) ÷ 1,000,000`. One conversation can trigger multiple calls. Check your provider's bill for actual charges.

**Troubleshooting** — Check the key for 401, balance for 402, model permissions for 403, and endpoint path and model ID for 404. For timeouts, check your network and proxy. If the response lacks `choices` or is not JSON, confirm the endpoint supports Chat Completions.

</details>

### For Agents · Send this to your assistant

```text
Please read the project guide at https://github.com/lingyuntianzong/passpoint.agent
Choose an installation method for my operating system and help me download, verify and launch PassPoint.agent.
```

An assistant with local execution access can follow [AGENTS.md](AGENTS.md) or use the standalone [SKILL.md](https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/skills/passpoint/SKILL.md). The [installer](scripts/install-windows.ps1) verifies a tagged release, extracts it to a separate directory and checks the local page. You handle consent and credentials.

## How your plan changes with you

- **Subjects and exams** — Describe your goals, deadlines and starting point in conversation. Each project keeps separate chat threads while all exams share a daily time budget.
- **Materials and maps** — Import PDF, DOCX, TXT, Markdown, CSV or JSON. Select a knowledge node to inspect the topic and its prerequisites. General references are distinguished from your own materials. Image-only scans need text extraction first.
- **Diagnostics and replanning** — Keep quiz evidence separate from self-reports and unknowns. Recalculate after a quiz or check-in and revisit earlier plans.
- **Shared workspace and memory** — The agent can bring up a map, schedule or quiz. You can switch or pin panels. Local subject records and study memory carry over between sessions.

## Design and data

**Natural language as the interface. Tool calls as action. Deterministic algorithms as the spine. Persistent memory as continuity.**

The model interprets requests, organizes information and selects tools. Code allocates minutes, applies scheduling constraints and records progress. You can check sources, revise the plan and choose a compatible model service.

The portable edition keeps its SQLite database, memory and settings in `data/` inside the extracted folder. Windows DPAPI protects keys entered in the UI. Before updating, close the old app and back up the whole `data/` folder. Install alongside the old version. The installer leaves existing records in place. A new computer or Windows account may require you to enter your key again.

**Local storage does not imply local inference.** Cloud requests may include messages, relevant study records, memory and excerpts or summaries from your materials. Web searches send queries to external services. Check your right to share the content and the provider's data policy first.

<details>
<summary>Run from source · Windows x64</summary>

We recommend Python 3.14 for source installs. Regression tests for this release ran on 3.14.4. Open PowerShell in the source root and check `python --version` before running these commands.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Start-PassPoint-Agent.cmd
```

For later launches, double-click `Start-PassPoint-Agent.cmd` in the source root. It prefers the project's `.venv` and stores data in `.astrometric/` by default. The launcher under `packaging/windows/` is for the portable build.

</details>

## Beta verification and feedback

- **Offline** — On Windows x64 with Python 3.14.4, 174 of 175 regression tests passed. One required a restricted PDF fixture and was skipped. The portable app launched in a fresh directory and displayed initial setup.
- **Simulated model** — A local test service exercised connection checks, streaming chat, text import, credential encryption and recovery after restart.
- **Live model** — This build has not been retested end to end with a live provider. Tool calls and streaming support vary. Check important conclusions yourself. No score is guaranteed.

In [Issues](https://github.com/lingyuntianzong/passpoint.agent/issues), include your version, OS and steps to reproduce. Remove keys, personal conversations and exam papers. [Release notes](RELEASE_NOTES.md) · [Apache-2.0 source license](LICENSE) · [Brand assets](NOTICE) · [Third-party notices](THIRD_PARTY.md)

## Built for humans. Ready for agents.

- **Agent-Friendly · Windows Beta** — Assistants can discover the installation guide, verify and extract the package, launch the app and check its status.
- **Agent-Callable · Planned** — Expose study tools to other assistants through a CLI, API or MCP.
- **Agent-Native · Long term** — Bring exam preparation into the personal AI assistant you already use.

### A closing note

In mechanics, it often takes more force to set a stationary object sliding than to keep it moving at a steady speed.

Studying for finals is much the same.

What overwhelms a student is often the stretch of blank time before the book even opens, long before any difficult derivation on the page. Twelve PDFs with names that make no sense, three exams crammed into the same week, and ten days that never seem enough, however you count them.

We built PassPoint.agent in the hope that it might give you that first little push.

It can’t remember the formulas for you. It can’t walk into the exam room in your place. And it won’t promise you a high score. It takes one job seriously. On that evening when you’re staring at the screen, it gathers up the scattered materials, breaks a vague sense of dread into concrete tasks, and translates “I don’t know what to do” into “Start with this section tonight.”

Where you draw the line is up to you. It might be sixty points. It might be the cutoff for the next round of admissions. Or it might simply be that tonight, at last, you turned to the first page.

—— 凌云天纵

<img src="docs/lingyuntianzong.png" alt="凌云天纵" width="48" />
