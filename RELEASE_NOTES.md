# 及格点.agent · PassPoint.agent v2.3.2-beta.1

首个公开 Windows x64 Beta。用自然语言建立备考档案，把资料、知识地图、诊断测评和多科学习计划放进同一个本地工作台。

**Windows 10/11 x64** · 下载下方 `PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip` 与 `SHA256SUMS`。在下载目录执行以下命令，对照同名条目的 SHA-256。校验一致后完整解压到新目录，双击 `Start-PassPoint.cmd`。自带 Python 3.13.17，无需另配环境。

```powershell
Get-FileHash -Algorithm SHA256 .\PassPoint.agent-v2.3.2-beta.1-Windows-x64.zip
```

**For agents** · [Install guide](https://github.com/lingyuntianzong/passpoint.agent/blob/v2.3.2-beta.1/AGENTS.md) · [Standalone Skill](https://raw.githubusercontent.com/lingyuntianzong/passpoint.agent/v2.3.2-beta.1/skills/passpoint/SKILL.md) · [Windows installer](https://github.com/lingyuntianzong/passpoint.agent/blob/v2.3.2-beta.1/scripts/install-windows.ps1)

- 首次使用请自行阅读说明并配置兼容模型。学习记录保存在本地，云端推理可能向服务商发送相关内容并产生费用。更新前关闭旧版，备份 `data/`。新版独立安装，不自动搬迁数据。
- 已验证离线启动和本地模拟模型流程。源码回归 174 通过、1 跳过。此包未重测真实模型端到端兼容性。
- `PassPoint.agent-v2.3.2-beta.1-Source.zip` 为本标签源码。清单覆盖团队上传的两个 ZIP。GitHub 自动生成的源码归档另列。

**English** · Verify the Windows ZIP against SHA256SUMS, extract it in full and run `Start-PassPoint.cmd`. Connect your own compatible model after reviewing the usage notice. Cloud calls may send study content and incur charges. Back up `data/` before updating. Offline startup and simulated inference were tested. Live provider compatibility remains unverified for this package.

[中文说明](https://github.com/lingyuntianzong/passpoint.agent/tree/v2.3.2-beta.1) · [English guide](https://github.com/lingyuntianzong/passpoint.agent/blob/v2.3.2-beta.1/README.en.md) · [Apache-2.0](https://github.com/lingyuntianzong/passpoint.agent/blob/v2.3.2-beta.1/LICENSE) · [Issues](https://github.com/lingyuntianzong/passpoint.agent/issues)
