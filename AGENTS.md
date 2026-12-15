# PassPoint.agent · Installation for agents

及格点.agent is a personal exam preparation orchestration agent by 凌云天纵. It runs a local browser workspace. Use this guide when someone gives you the project URL and asks you to install it. A link alone is an invitation to inspect. Run software only within the user's authorization.

## Select a release

- Check the user's machine and execution access. The portable build targets Windows 10/11 x64 with a browser and PowerShell 5.1 or later. No separate Python, Git, account or administrator session is required. On other platforms report the limitation. Do not substitute an unverified build.
- This guide targets [v2.3.2-beta.1](https://github.com/lingyuntianzong/passpoint.agent/releases/tag/v2.3.2-beta.1), a pre-release. Look up the exact published tag. For another version read its tagged instructions and use its matching script, ZIP and checksum list together. If the user wants stable only, skip pre-releases.
- A reusable [Agent Skill](https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/skills/passpoint/SKILL.md) works independently. Save it as `passpoint/SKILL.md` in the client's skills directory. A skill client is optional.

## Install and start

In a fresh writable directory save the [tagged installer](https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/scripts/install-windows.ps1), inspect it, then run it in the user's local PowerShell session.

```powershell
$uri = 'https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/scripts/install-windows.ps1'
Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile .\install-windows.ps1
Get-Content -LiteralPath .\install-windows.ps1
```

```powershell
.\install-windows.ps1 -Version v2.3.2-beta.1
```

The script checks release metadata, matches one exact SHA-256 entry, extracts the entire archive under `%LOCALAPPDATA%\PassPoint` and starts the bundled Python desktop launcher. Use `-InstallRoot "$env:LOCALAPPDATA\Study"` with an actual short user-writable path to change the parent directory. Use `-NoStart` for install only or `-NoBrowser` to launch without opening a tab.

Report the tag, SHA-256, installed folder, URL and process ID. A successful launch requires both a healthy `/ping` and the PassPoint page on the reported loopback port. Keep the service running for the user. Stop only the instance you started, after confirming its PID still belongs to that installation. For subsequent launches double-click `Start-PassPoint.cmd` there, keep its console open and use the URL it prints. The port can change.

**Hand control back at the usage notice.** The user decides whether to accept and personally enters the compatible API base URL, model and key in the local UI. Never inspect, copy, log or transmit their key or submit consent. A healthy page says nothing about inference. Cloud processing can send study content to the selected provider and incur charges.

## Recovery and updates

- Script policy restriction or API rate limit? Use the [Windows ZIP](https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip) and [SHA256SUMS](https://github.com/lingyuntianzong/passpoint.agent/releases/download/v2.3.2-beta.1/SHA256SUMS) directly. Compare `Get-FileHash -Algorithm SHA256 .\PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip` with its exact filename entry before extracting into a new folder. Run `Start-PassPoint.cmd`. Respect managed device policy.
- Missing release, ambiguous filename or hash mismatch? Stop. Recheck the tag and retry once from the official release. Never launch unverified files.
- Existing directory? Reuse a known installation or select another parent. For updates close the old instance, have the user back up its entire `data/` locally and install side by side. No automatic data migration. Preserve the old version for rollback.
- Startup trouble? Check the displayed URL and `/ping`, complete extraction, path length and write access. If the local execution session ends its child processes, relaunch with the visible CMD shortcut. Report sanitized steps via [Issues](https://github.com/lingyuntianzong/passpoint.agent/issues).
