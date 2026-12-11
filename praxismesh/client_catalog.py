"""上游入口目录：不下载、执行或复制第三方技能/Hook。"""


def recommendations():
    return [
        {"id": "find-skills", "name": "find-skills", "kind": "skill", "client": "all",
         "description": "用自然语言查找 skills.sh 生态的现成技能，先复用再实现。",
         "source": "https://github.com/vercel-labs/skills", "docs": "https://skills.sh/",
         "commands": {client: [f"npx skills add vercel-labs/skills --skill find-skills -a {client}"]
                      for client in ("claude-code", "codex")},
         "note": "上游 Vercel 工具；首次 npx 会下载并执行软件。默认项目级，先检查内容、许可和具体版本。"},
        {"id": "frontend-design", "name": "frontend-design", "kind": "skill", "client": "claude-code",
         "description": "界面设计与交互实现指导；适合工作台、网站和前端迭代。",
         "source": "https://github.com/anthropics/claude-plugins-official/tree/main/plugins/frontend-design",
         "docs": "https://code.claude.com/docs/en/discover-plugins",
         "commands": {"claude-code": ["/plugin install frontend-design@claude-plugins-official"]},
         "note": "通过 Claude Code 官方插件市场安装，不复制本机技能；许可由上游 LICENSE.txt 规定。"},
        {"id": "oh-my-claudecode", "name": "Oh My Claude Code", "kind": "plugin", "client": "claude-code",
         "description": "复用原生插件提供的 skills、协作工具与生命周期 hooks。",
         "source": "https://github.com/Yeachan-Heo/oh-my-claudecode",
         "docs": "https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/REFERENCE.md",
         "commands": {"claude-code": ["/plugin marketplace add https://github.com/Yeachan-Heo/oh-my-claudecode",
                                       "/plugin install oh-my-claudecode", "/oh-my-claudecode:omc-setup"]},
         "note": "在 Claude Code 内逐条输入。设置可能改变 hooks 或用户指令，先审阅差异；已安装则复用，不重复部署或接管。"},
    ]
