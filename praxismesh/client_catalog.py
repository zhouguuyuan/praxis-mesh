"""Upstream entry catalog; no third-party skill/Hook downloads, execution or copying."""


def recommendations():
    return [
        {"id": "find-skills", "name": "find-skills", "kind": "skill", "client": "all",
         "description": "Find existing skills in the skills.sh ecosystem using natural language; reuse before implementing.",
         "source": "https://github.com/vercel-labs/skills", "docs": "https://skills.sh/",
         "commands": {client: [f"npx skills add vercel-labs/skills --skill find-skills -a {client}"]
                      for client in ("claude-code", "codex")},
         "note": "Upstream Vercel tool; the first npx downloads and executes software. Project scope by default; inspect content, license and exact version first."},
        {"id": "frontend-design", "name": "frontend-design", "kind": "skill", "client": "claude-code",
         "description": "Interface design and interaction guidance for workbenches, websites and frontend iteration.",
         "source": "https://github.com/anthropics/claude-plugins-official/tree/main/plugins/frontend-design",
         "docs": "https://code.claude.com/docs/en/discover-plugins",
         "commands": {"claude-code": ["/plugin install frontend-design@claude-plugins-official"]},
         "note": "Install through the official Claude Code plugin marketplace rather than copying local skills; upstream LICENSE.txt governs licensing."},
        {"id": "oh-my-claudecode", "name": "Oh My Claude Code", "kind": "plugin", "client": "claude-code",
         "description": "Reuse skills, collaboration tools and lifecycle hooks supplied by native plugins.",
         "source": "https://github.com/Yeachan-Heo/oh-my-claudecode",
         "docs": "https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/REFERENCE.md",
         "commands": {"claude-code": ["/plugin marketplace add https://github.com/Yeachan-Heo/oh-my-claudecode",
                                       "/plugin install oh-my-claudecode", "/oh-my-claudecode:omc-setup"]},
         "note": "Enter commands individually in Claude Code. Settings may alter hooks or user instructions; review diffs first and reuse existing installs without redeployment or takeover."},
    ]
