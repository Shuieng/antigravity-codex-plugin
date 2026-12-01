<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/hero-light.svg">
    <img src=".github/assets/hero-light.svg" alt="antigravity-codex-plugin 主视觉横幅" width="100%">
  </picture>

  <br><br>

  <p>
    <a href="https://github.com/yss-off/antigravity-codex-plugin/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/yss-off/antigravity-codex-plugin/test.yml?branch=main&style=flat-square&label=tests" alt="Tests"></a>
    <a href="https://github.com/yss-off/antigravity-codex-plugin/releases"><img src="https://img.shields.io/github/v/release/yss-off/antigravity-codex-plugin?style=flat-square&color=0ea5e9&label=release" alt="Release"></a>
    <img src="https://img.shields.io/badge/python-3.9%2B%20stdlib--only-10b981?style=flat-square" alt="Python 3.9+ 纯标准库">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-64748b?style=flat-square" alt="MIT 开源协议"></a>
  </p>

  <p>
    <a href="README.md">English</a> · <strong>简体中文</strong>
    &nbsp;&nbsp;|&nbsp;&nbsp;
    <a href="#快速开始">快速开始</a> ·
    <a href="#为什么用-antigravity-codex-plugin">痛点对比</a> ·
    <a href="#核心工作流">核心工作流</a> ·
    <a href="#系统架构">系统架构</a> ·
    <a href="#cli-速查手册">CLI 速查</a>
  </p>
</div>

---

## 快速开始

使用 Antigravity CLI 从 GitHub 一行安装：

```bash
agy plugin install https://github.com/yss-off/antigravity-codex-plugin
```

安装后可在 Antigravity 中打开 `customization://antigravity-codex-plugin` 查看状态，并执行一次预检确认本机 Codex CLI 就绪：

```bash
python3 ~/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-delegate/scripts/codex_run.py status
```

接着直接在任意 Antigravity `Conversation` 中用自然语言触发内置的 `codex-delegate` 与 `codex-roundtable` 技能即可：

| 使用场景 | 对话中直接这样说 |
| :--- | :--- |
| **深度只读审计** | *“交给 Codex 在后台用 `xhigh` 深度审计这个模块的并发风险。”* |
| **隔离 Worktree 改代码** | *“让 Codex 在隔离 Git Worktree 里重构重试逻辑，改完我先看 Diff。”* |
| **三方圆桌讨论** | *“拉上 Codex 一起讨论缓存方案的架构权衡。”* |
| **无偏对抗式审查** | *“开一个全新的 Codex 线程，对照决议文档对当前改动做对抗式审查。”* |

<details>
<summary><b>其他安装方式：纯净运行时拷贝、开发者 <code>--link</code> 软链模式与无损回滚（<code>install_local.sh</code>）</b></summary>

<br>

如果你希望只把纯净运行时文件（`plugin.json`、`README.md`、`assets`、`rules`、`skills`，自动剔除 `__pycache__`）独立拷入 `~/.gemini/config/plugins/antigravity-codex-plugin`，自动备份/恢复之前手动安装过的独立 `codex-roundtable` / `codex-delegate` 技能，或在本地开发时开启软链接热更新，请使用仓库脚本：

```bash
git clone https://github.com/yss-off/antigravity-codex-plugin.git
cd antigravity-codex-plugin

# 推荐（默认实体拷贝模式）：兼容 Antigravity 桌面端/IDE 与 `agy` CLI，删移克隆目录不影响插件
./scripts/install_local.sh install

# 开发者调试模式（可选）：软链至当前源码目录，改代码实时生效
./scripts/install_local.sh install --link

# 查看安装模式（copy / link）、资产完整性与备份状态
./scripts/install_local.sh status
./scripts/install_local.sh status --json

# 一键卸载并自动恢复安装前备份的旧版独立技能
./scripts/install_local.sh uninstall
```

*（若直接通过 `agy plugin install` 安装，卸载请运行 `agy plugin uninstall antigravity-codex-plugin`；脚本支持通过 `GEMINI_CONFIG_DIR` 与 `CODEX_DELEGATE_CACHE_DIR` 自定义路径。）*

</details>

---

## 为什么用 `antigravity-codex-plugin`？

通过传统同步 MCP 工具调用 Codex，既会在 **3 分钟硬超时墙** 处被中途强杀，也容易在多智能体讨论中出现锚定偏误、礼貌性顺从与自我审查盲区。

| 核心痛点 | 传统同步调用 | 使用 `antigravity-codex-plugin` 之后 |
| :--- | :--- | :--- |
| **深度审计与长排障** | 3 分钟强制中断，原始事件流灌满主 `Conversation` | 独立进程组异步后台运行（无超时上限），完成后返回 ≤ 8 KB 精简信封 |
| **委派代码修改** | 直接改写当前主工作区，回滚成本高 | `--write` 默认在隔离临时 Git Worktree 中执行，审完 Diff 再决定合并或清理 |
| **多轮三方讨论** | 提示词锚定、礼貌改口、堆砌机器黑话与套娃互调 | 同语种 `Neutral Brief` + 复杂议题 2–3 子轨并行取证 + 单轮缺口补查与幕后 `Backstage Cross-Check`（上限 2 轮）+ 前台平实人话转译 |
| **长对话上下文压缩** | `/compact` 后丢失既有事实与锁定结论 | 磁盘持久化三桶 `Roundtable Ledger`，≥ 100 万 Token 或切主题时平滑轮换线程 |
| **实现后代码审查** | 参与设计的同一线程审查自己代码，存在确认偏误 | 强制在全新 `Codex Thread` 中执行 `adversarial-review --fresh` 对照 `Resolution Brief` 审计 |

---

## 核心工作流

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/workflow-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/workflow-light.svg">
    <img src=".github/assets/workflow-light.svg" alt="codex-delegate 与 codex-roundtable 工作流示意图" width="100%">
  </picture>
</div>

---

## 系统架构

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/architecture-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/architecture-light.svg">
    <img src=".github/assets/architecture-light.svg" alt="antigravity-codex-plugin 系统架构图" width="100%">
  </picture>
</div>

| 组件 | 路径 | 职责说明 |
| :--- | :--- | :--- |
| **插件清单** | `plugin.json` | 注册 `antigravity-codex-plugin` 插件（`customization://antigravity-codex-plugin`），声明元数据与推荐提示词。 |
| **极薄路由规则** | `rules/AGENTS.md` | 严格控制在 ≤ 3 非空行（无 YAML 头），将 Codex 任务无缝路由至异步后台插件。 |
| **异步委派技能与运行器** | `skills/codex-delegate/` | 通过 `scripts/codex_run.py` 管理 `Codex Thread` 生命周期、隔离写操作与代码审查。 |
| **三方圆桌技能与控制器** | `skills/codex-roundtable/` | 通过 `scripts/roundtable_ctl.py` 维护三桶 `Roundtable Ledger`、独立会话派生与 `Resolution Brief`。 |

---

## CLI 速查手册

<details>
<summary><b>1. 委派运行器（<code>skills/codex-delegate/scripts/codex_run.py</code>）— 8 个子命令与示例</b></summary>

<br>

| 子命令 | 默认沙箱 | 功能说明 |
| :--- | :--- | :--- |
| `status` | 只读探针 | 检查 Codex 启动器解析链、代理 TCP 连通性（`proxy_url`、`proxy_reachable`）、版本号、默认配置与缓存路径。 |
| `start` | `read-only` | 通过 `--prompt-file` 或标准输入（`-`）启动新 `Codex Thread`；支持 `--fresh`（默认关闭 Codex 持久记忆，可传 `--with-memories` 开启）、`--write`（隔离 Worktree）与 `--in-place`。 |
| `reply` | `read-only` | 续接已有 `Codex Thread`（`<thread_id>` 或 `--last`），自动进入该线程未清理的隔离 Worktree 并强制沙箱边界。 |
| `fork` | `read-only` | 从已有 `<thread_id>` 分叉出全新独立 `Codex Thread`（`--write` 默认分配全新隔离 Worktree）。 |
| `review` | `read-only` | 代码缺陷与回归审查（支持 `--uncommitted`、`--base <branch>`、`--commit <sha>` 或经 `stdin`/`--prompt-file` 传入重点）。 |
| `adversarial-review` | `read-only`（`--fresh`） | 审慎质疑视角的架构、回滚与边界漏测审查，默认隔离持久记忆，要求精确 `file:line` 引用，支持 `--spec <path>` 与 `--files <path>`（支持未跟踪文件）。 |
| `cancel` | 进程组终止 | 向指定 `<run_id>` 的整个子进程组发送 `SIGTERM` → `SIGKILL` 并标记 `meta.json` 为已取消（绝不覆盖已结束任务状态）。 |
| `cleanup` | Worktree 清理 | 按 `<run_id>` 或 `--all` 安全清理 `<cache_dir>/worktrees/` 下的临时 Git Worktree，不影响主工作区。 |

```bash
RUNNER="$HOME/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-delegate/scripts/codex_run.py"

# 环境就绪预检
python3 "$RUNNER" status

# 发起高推理强度只读架构审计（后台运行无 3 分钟截断）
python3 "$RUNNER" start --cwd . --reasoning-effort xhigh --prompt-file brief.md

# 通过标准输入（heredoc）续接或分叉已有 Codex Thread，避免 Shell 转义损坏
python3 "$RUNNER" reply <thread_id> - <<'EOF'
补充核查异常恢复路径上的边界条件。
EOF
python3 "$RUNNER" fork <thread_id> - <<'EOF'
探索不引入锁的替代实现方案。
EOF

# 在隔离 Git Worktree 中执行授权的代码修改
python3 "$RUNNER" start --cwd . --write --prompt-file task.md

# 常规审查与对照决议简报的 --fresh 对抗式审查
python3 "$RUNNER" review --cwd . --uncommitted
python3 "$RUNNER" adversarial-review --fresh --cwd . --spec resolution_brief.md --base main

# 取消运行中的任务或清理临时 Worktree
python3 "$RUNNER" cancel <run_id>
python3 "$RUNNER" cleanup --all
```

</details>

<details>
<summary><b>2. 圆桌控制器（<code>skills/codex-roundtable/scripts/roundtable_ctl.py</code>）— 7 个子命令与示例</b></summary>

<br>

| 子命令 | 功能说明 |
| :--- | :--- |
| `init` | 在当前 `Conversation` 初始化三桶圆桌台账（`ledger.json` + `ledger.md`）。 |
| `show` | 单次调用恢复完整台账摘要（跨 `/btw` 升级与 `/compact` 均支持会话 ID 别名自动寻址）。 |
| `update` | 更新活跃 `Codex Thread` ID、真实上下文占用（`--context-tokens`/`--context-window`）或净增量 Token（`--add-net-input-tokens`）与三桶条目。 |
| `rotate-check` | 检查是否因大议题切换、上下文占用 ≥ 70% 或累计净输入 ≥ 1,000,000 Token 建议轮换全新 `--fresh` `Codex Thread`。 |
| `spawn` | 生成 `handoff_brief.md` 并调用 `ConversationService` 创建独立圆桌 `Conversation`（离线时自动降级输出可复制交接块）。 |
| `reopen` | 将已结案台账重新打开为 `active`，便于实施前按最新讨论修订决议。 |
| `resolve` | 归档未决权衡项、生成定稿 `resolution_brief.md`（支持 `--standalone` 抑制回链并保留父血缘、`--replace-decisions` 原地修订、`--base`/`--files` 指定复核目标），并输出 `--fresh` 审查命令。 |

```bash
RT_CTL="$HOME/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-roundtable/scripts/roundtable_ctl.py"

# 原地初始化圆桌台账，或派生独立讨论 Conversation
python3 "$RT_CTL" init --topic "Worktree 隔离写策略设计"
python3 "$RT_CTL" spawn --topic "Worktree 隔离写策略设计" --question "对比自管 Git Worktree 隔离写入与原地直接修改的可观测性"

# 记录三桶条目与 Token 水位，检查线程轮换建议
python3 "$RT_CTL" update --roundtable-id <id> --codex-thread-id <tid> --increment-round --add-input-tokens 42000 --add-fact "codex_run.py 默认使用 start_new_session=True"
python3 "$RT_CTL" rotate-check --roundtable-id <id>

# 定稿生成 Resolution Brief 并获取回跳指令
python3 "$RT_CTL" resolve --roundtable-id <id> --decision "--write 默认在隔离 Git Worktree 中执行" --verify "python3 -m pytest -v"
```

</details>

<details>
<summary><b>3. 环境要求与安全护栏</b></summary>

<br>

**环境要求**
- **OpenAI Codex CLI**（`@openai/codex`），已完成登录鉴权（`codex --version`）。按固定优先级解析：`$CODEX_BIN` → `~/.local/bin/codex`（保留本机代理封装脚本如 `clash-proxy.env`）→ NVM 最新版 `@openai/codex` → 系统 `PATH`。
- **Python 3.9+**（纯标准库实现，零第三方 `pip` 运行时依赖）。
- **Git**（用于代码库审查及 `--write` 隔离 Worktree 创建）。

**安全护栏**
- **探索与审查默认强制只读沙箱**：`start`、`reply`、`fork`、`review`、`adversarial-review` 显式注入 `read-only` 沙箱，拒绝通过 `-c/--config` 篡改沙箱或审批策略，`--add-dir` 仅限配合 `--write`，绝不暴露 `--dangerously-bypass-approvals-and-sandbox`。
- **写操作默认隔离 Worktree**：`--write` 默认在独立临时 Git Worktree 中修改并登记于 `meta.json`，非 Git 目录未显式附加 `--in-place` 会立即报错拒绝。
- **标准输入 / 文件句柄传参**：所有提示词均经由 `stdin` 或 `--prompt-file` 传输，避免多行代码、引号与公式在 Shell 拼接时损坏。
- **进程组原子回收**：子进程运行在独立会话进程组（`start_new_session=True`），`cancel` 或中断信号会完整清理整棵进程树。
- **实时观测与 Codex 桌面端可见性**：运行期间 `thread_id`、`progress` 进度计数与非致命 `warnings` 会实时写入 `meta.json`（原始事件流写入 `events.jsonl`）。由于 Codex 桌面端侧栏默认过滤无头批处理 `codex exec`（`source='exec'`），如需在服务器终端查看或接管，请运行 `codex resume --include-non-interactive` 或 `codex resume <thread_id>`。

</details>

---

## 文档、测试与协议

- **领域词汇表**：[GLOSSARY.md](GLOSSARY.md) — 定义六大核心统一语言术语（`Conversation`、`Codex Thread`、`Neutral Brief`、`Backstage Cross-Check`、`Roundtable Ledger`、`Resolution Brief`）。
- **架构决策记录**：[docs/adr/](docs/adr/) — [ADR 0001](docs/adr/0001-cli-companion-over-sync-mcp.md)（零依赖 CLI 伴生运行器）与 [ADR 0002](docs/adr/0002-evidence-gated-roundtable-and-fresh-review.md)（证据门控幕后核验与 `--fresh` 审查）。
- **自动化测试**：运行 `python3 -m pytest -v`（50 项测试覆盖插件清单、异步运行器、圆桌控制器、分档取证与防套娃/人话转译规范及隔离 `$HOME` 安装/卸载/恢复流程）。
- **开源协议**：[MIT](LICENSE) © 2026 Shuieng
