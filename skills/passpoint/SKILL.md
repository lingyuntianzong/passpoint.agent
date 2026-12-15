---
name: passpoint
description: Install, verify, launch, update or troubleshoot PassPoint.agent (及格点.agent) on Windows x64. Use when a user asks for setup from the project link or needs help starting a personal exam preparation workspace.
---

# PassPoint.agent

This file is self-contained. To reuse it, save the [tagged file](https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/skills/passpoint/SKILL.md) as `passpoint/SKILL.md` in a supported skills directory. No repository checkout is needed.

## Choose the action

1. Confirm that execution is authorized on the user's machine. Check Windows 10/11 x64, PowerShell 5.1+ and a browser. Other systems have no verified portable build. When execution is unavailable give the [manual instructions](https://github.com/lingyuntianzong/passpoint.agent/tree/v2.3.2-beta.1) and report that installation was not run.
2. For a known installation run its `Start-PassPoint.cmd` once and keep that console open. Use the printed loopback address. Do not reinstall to solve a model configuration issue.
3. For a new installation use [v2.3.2-beta.1](https://github.com/lingyuntianzong/passpoint.agent/releases/tag/v2.3.2-beta.1) if pre-releases are acceptable. For updates consult [published releases](https://github.com/lingyuntianzong/passpoint.agent/releases), use the chosen tag's Skill and matching installer, stop the previous instance and have the user back up its local `data/`. Keep installations separate. Never replace or automatically migrate a workspace.

## Install the pinned Beta

Save the official script to a fresh writable directory. Inspect it before execution.

```powershell
$uri = 'https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/scripts/install-windows.ps1'
Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile .\install-windows.ps1
Get-Content .\install-windows.ps1
```

```powershell
.\install-windows.ps1 -Version v2.3.2-beta.1
```

The script checks the published tag, downloads the Windows x64 ZIP and SHA256SUMS, verifies the hash and extracts to a new version folder under `%LOCALAPPDATA%\PassPoint`. Use `-InstallRoot` for a different parent, `-NoStart` for installation only or `-NoBrowser` for a background launch. No Python setup or elevation is needed.

If blocked by policy, use the release page and compare `Get-FileHash -Algorithm SHA256 .\PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip` with the matching SHA256SUMS entry. Extract the entire verified ZIP into a fresh directory and start the CMD file. Stop on a missing or mismatched hash. For startup errors check write access, complete extraction and the actual port.

## Hand off

Confirm `GET /ping` returns `ok: true` and the root page loads on the reported loopback URL. Return version, hash, path, URL and stop instructions. For the background service report its PID. For CMD use Ctrl+C. Never accept the notice, request or inspect a key, or submit configuration for the user.

Guide the user to read the notice and enter their own compatible model endpoint, model ID and key locally. Cloud inference may transmit study information and cost money. After their connection test, suggest describing one subject, exam date, available minutes and current level in chat. Do not send study materials or claim model success based on a health check.
