# MailFlow Skill

让支持 Agent Skills 的助手按需汇总、查找和整理自托管 [MailFlow](https://github.com/maathimself/mailflow) 中的邮件。一个 Skill 覆盖所有启用的收件箱，无需常驻进程或 MCP 服务。脚本负责取数与执行操作，助手负责判断重要性、归纳会话和生成中文摘要。

| 你可以这样说 | 助手会怎么做 |
| --- | --- |
| 给我一份邮件日报，已读的重要邮件也要看 | 查看过去 24 小时的来信，提取行动项、期限，附原信链接 |
| 今天还有哪些未读？之前积压的单列 | 按本机时区区分今天和历史，报告当前未读状态 |
| 在所有收件箱找上个月的续费通知 | 逐个查询启用的账号，必要时核对正文 |
| 整理订阅邮件，先给我清单 | 预览候选邮件和动作，确认后再执行 |

## 安装

适用于 Windows、Python 3.11+ 和提供个人 API 令牌的 MailFlow。已在 Windows、Python 3.13、pywin32 312、MailFlow 4.8.2 上验证。仅支持可信的 HTTPS 服务地址。

1. 使用技能管理器从本仓库安装 [skills/mailflow](skills/mailflow)，或把这个目录作为完整的 `mailflow` 技能挂载到客户端。保留 `SKILL.md` 与 `scripts/` 的相对位置。
2. 确保运行脚本的 Python 能导入 `win32cred`。如需安装依赖，可在仓库根目录用 PowerShell 建立独立虚拟环境。启动助手时也要让它使用这个环境。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

3. 在 MailFlow 的「设置 → 安全 → API 令牌」创建专用令牌。管理员需要先打开服务器开关。摘要和搜索只需 **读取**，需要整理时再勾选 **整理**。不授予草稿或附件权限。
4. 在自己的终端进入技能目录，将示例地址换成你的 MailFlow 源站地址，保留自定义端口，末尾不加 `/api`。等到隐藏输入提示出现后再粘贴令牌。

```powershell
Set-Location .\skills\mailflow
python -B scripts/client.py https://mail.example.org
python -B scripts/mailflow.py status
```

出现 `Saved` 后，令牌保存在当前用户的 Windows 凭据管理器 `MailFlow/PersonalSkill`。同一 Windows 用户只保存一套连接，重新配置会覆盖旧连接。停用或泄露时在服务端撤销令牌。

## 使用与限制

- 可先运行 `python -B scripts/mailflow.py daily` 查看候选邮件。更多命令见 [SKILL.md](skills/mailflow/SKILL.md)。脚本返回 JSON，不会自行定时运行。
- 默认范围是启用账号的收件箱，包含未加入统一收件箱的账号。日期取邮件日期，未读为查询时的状态。同步延迟、正文缓存和分词可能影响搜索结果。每个账号需要分别翻页。
- 整理支持已读、未读、加星、取消星标、归档、移动和分类。只处理收件箱中的邮件，每批最多 30 封。执行前会比对预览指纹。指纹用于发现清单变化，人工确认由助手遵循技能指令执行。建议只看摘要的用户仅授予读取权限。
- 脚本不提供发信、删除或更改规则的命令。查询结果可能包含私人邮件、验证码或重置链接，使用前请确认助手的数据处理方式。不要分享令牌、完整终端输出或带有私人信息的日志。
