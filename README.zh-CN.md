<p align="center">
  <img src="assets/logo.svg" alt="codex-delegate logo" width="96" height="96">
</p>

<h1 align="center">codex-delegate</h1>

<p align="center">
  <strong>零第三方运行依赖的 Antigravity 插件：提供无 3 分钟 MCP 超时截断的 Codex CLI 异步委派、Git Worktree 隔离写操作、基于规范文档的对抗式代码审查，以及证据门控的三方圆桌讨论。</strong>
</p>

<p align="center">
  <a href="README.md">English</a> | 简体中文
</p>

---

## 为什么做这个插件？

在交互式宿主环境（Antigravity）中深度调用 OpenAI Codex 时，通常会遇到两类系统性瓶颈——**同步通信超时墙**与**多智能体讨论失真**：

1. **打破外部 MCP 同步调用的 3 分钟硬超时墙**：
   - 宿主对外部 MCP 工具调用设有 **3 分钟同步硬超时**，`high` / `xhigh` 推理强度的架构审计、跨模块排障与多轮 `Codex Thread` 推演会被中途强杀并丢弃中间进展，同时还会把冗长的事件流直接灌入宿主 `Conversation` 上下文。
   - `codex-delegate` 用零依赖 Python 标准库后台运行器（`codex_run.py`）替代同步 MCP 调用：子进程以独立进程组（`start_new_session`）异步运行，**默认不设人为超时上限**；原始 JSONL 事件流与 stderr 日志保存在仓库外的 `~/.cache/codex-delegate/` 中，完成后通过响应式任务唤醒返回精简结果信封（$\le$ 8 KB 直接内联返回；超长报告自动返回首尾结构化预览与完整 `last_message.md` 路径）。
2. **修复三方圆桌讨论的常见失效模式（`codex-roundtable`）**：
   - 传统多轮 AI 讨论容易陷入开场提示词锚定、为躲超时而禁止跑验证脚本、礼貌性顺从（从正确改口为错误）、主持人自我偏好、上下文压缩（`/compact`）后失忆、手拼本地 HTTP 创建会话报错，以及“参与方案设计的同一 `Codex Thread` 审查自己方案代码”的确认偏误。
   - `codex-roundtable` 配合 `roundtable_ctl.py` 固化了可验证的三方审议协议：
     - **双盲并行与无偏 `Neutral Brief`**：首轮提问及中途每个新子议题均以不带倾向的 `Neutral Brief` 发送给 Codex，同时明确允许 Codex 运行只读验证脚本。
     - **证据门控的幕后交叉核验（`Backstage Cross-Check`）**：事实性分歧默认在幕后进行 **1 轮**代码/数据核对；仅当第 1 轮产出了新的脚本实测数据或新发现的代码证据时才允许进行第 **2 轮（硬上限 2 轮）**，杜绝无新证据的空转辩论。
     - **反顺从规则与中立书记员综合**：输出自动适配用户当前对话语言，保留 Codex 核心论点与原始 `last_message.md` 路径，并强制将共同建议标注为 `[Grounded: <文件:行号或实测数据>]` 或 `[Hypothesis: <最低成本证伪检查>]`。
     - **磁盘持久化的三桶台账（`Roundtable Ledger`）与线程轮换**：将“已核实事实（Verified Facts）”、“可证伪技术主张（Falsifiable Technical Claims）”与“规范性权衡及锁定决策（Normative Trade-offs & Locked Decisions）”落盘保存，无惧 `/compact` 压缩，并在大议题切换或累计输入达到约 100 万 Token 时平滑轮换轻量新 `Codex Thread`。
     - **独立 `Conversation` 派生与 `Resolution Brief` 回跳闭环**：通过 `ConversationService` 一键创建独立讨论会话（环境受限时自动降级生成可复制交接块），定稿时生成结构化 `Resolution Brief` 与回跳父 `Conversation` 的 `conversation://` 链接。
     - **强制 `--fresh` 全新线程实现后对抗审查**：代码实现完成后，强制开启全新的 `--fresh` `Codex Thread` 对照 `Resolution Brief` 进行对抗式 Diff 审查，彻底隔离共同设计偏误。

---

## 系统架构与核心组件

```mermaid
flowchart LR
    subgraph Host["Antigravity 宿主 Conversation"]
        Rule["rules/AGENTS.md (<= 3 行极薄路由规则)"]
        DelSkill["Skill: codex-delegate"]
        RtSkill["Skill: codex-roundtable"]
    end

    subgraph Runner["异步 CLI 伴生运行器 (Python 标准库)"]
        CRun["codex_run.py (独立进程组 + Stdin 管道)"]
        RCtl["roundtable_ctl.py (三桶台账 + 会话派生)"]
    end

    subgraph Storage["外部隔离缓存 (~/.cache/codex-delegate)"]
        RunCache["runs/<run_id>/ (meta.json, events.jsonl, last_message.md)"]
        WT["隔离 Git Worktree (--write 默认模式)"]
        Ledger["roundtables/<id>/ (ledger.json, handoff_brief.md, resolution_brief.md)"]
    end

    Codex["本机 Codex CLI (@openai/codex)"]
    ConvRPC["ConversationService (独立圆桌会话)"]

    Rule --> DelSkill & RtSkill
    DelSkill --> CRun
    RtSkill --> CRun & RCtl
    CRun -->|"默认只读沙箱 / Worktree 隔离写入"| Codex
    CRun --> RunCache & WT
    RCtl --> Ledger
    RCtl -. "CreateConversation / 降级交接" .-> ConvRPC
```

### 插件目录组成

| 组件 | 路径 | 职责说明 |
| :--- | :--- | :--- |
| **插件清单** | `plugin.json` | 注册 `codex-delegate` 插件（`customization://codex-delegate`），声明元数据与推荐提示词。 |
| **极薄路由规则** | `rules/AGENTS.md` | 严格控制在 $\le$ 3 非空行（无 YAML 头），以极低上下文开销将 Codex 任务引导至异步插件技能。 |
| **异步委派技能与运行器** | `skills/codex-delegate/` | 模型按需加载的委派技能 + `scripts/codex_run.py`，负责 `Codex Thread` 生命周期、隔离写操作与代码审查。 |
| **三方圆桌技能与控制器** | `skills/codex-roundtable/` | 模型按需加载的圆桌技能 + `scripts/roundtable_ctl.py`，负责三桶 `Roundtable Ledger`、独立会话创建与 `Resolution Brief`。 |

---

## 环境要求

- **OpenAI Codex CLI**（`@openai/codex`），已完成登录或配置鉴权（可通过 `codex --version` 验证）。
  - `codex_run.py` 按固定优先级自动解析可执行文件：`$CODEX_BIN` $\rightarrow$ `~/.local/bin/codex`（自动保留本机代理封装脚本，如 `clash-proxy.env`） $\rightarrow$ NVM 中版本号最新的 `@openai/codex` $\rightarrow$ 系统 `PATH`。
- **Python 3.9+**（纯标准库实现，无需安装任何第三方 `pip` 运行时依赖）。
- **Git**（用于代码库上下文、`review` / `adversarial-review` 差异审查及 `--write` 隔离 Worktree 创建）。

---

## 快速安装、状态检查与无损回滚

### 方式一：通过 `agy` CLI 从 GitHub 一键安装

```bash
agy plugin install https://github.com/yss-off/antigravity-codex-plugin
```

### 方式二：纯净运行时拷贝与旧版独立技能自动备份（`install_local.sh`）

如果你希望只把纯净运行时文件拷入 `~/.gemini/config/plugins/codex-delegate`（不带 `.git`、`tests`、`docs`），自动备份/恢复之前手动安装过的独立 `codex-roundtable` / `codex-delegate` 技能，或在本地开发时开启软链接热更新，请使用仓库自带脚本：

```bash
git clone https://github.com/yss-off/antigravity-codex-plugin.git
cd antigravity-codex-plugin

# 推荐（默认实体拷贝模式）：将纯净运行时资产独立复制到 ~/.gemini/config/plugins/codex-delegate
# 兼容 Antigravity 桌面端/IDE 与 `agy` CLI 双端识别，且后续移动或删除源码目录不影响已安装插件
./scripts/install_local.sh install

# 开发者调试模式（可选）：将运行时资产软链至当前仓库，方便本地改代码实时联调
./scripts/install_local.sh install --link

# 查看安装模式（copy / link）、资产完整性与备份状态（支持键值文本或 --json）
./scripts/install_local.sh status
./scripts/install_local.sh status --json
```

安装完成后，可在 Antigravity 中打开 `customization://codex-delegate` 查看插件状态，并运行预检命令确认本机 Codex CLI 就绪：

```bash
python3 ~/.gemini/config/plugins/codex-delegate/skills/codex-delegate/scripts/codex_run.py status
```

### 一键卸载与原有独立技能恢复

```bash
# 若通过 install_local.sh 安装（移除插件目录，并从 ~/.cache/codex-delegate/backup/
# 自动恢复安装前备份的独立 codex-roundtable 与 codex-delegate 技能目录）：
./scripts/install_local.sh uninstall

# 若直接通过 `agy plugin install` 安装：
agy plugin uninstall codex-delegate
```

> [!TIP]
> 安装脚本支持通过环境变量 `GEMINI_CONFIG_DIR`（默认 `$HOME/.gemini/config`）和 `CODEX_DELEGATE_CACHE_DIR`（默认 `${XDG_CACHE_HOME:-$HOME/.cache}/codex-delegate`）自定义路径。默认 `install` 仅复制运行时必需项（`plugin.json`、`README.md`、`assets`、`rules`、`skills`）并自动剔除 `__pycache__`，不把 `.git`、`tests`、`docs`、`scripts` 与 `.scratch` 带入插件目录，确保桌面端与 `agy plugin list` 均能完整识别全部技能与规则。

---

## CLI 子命令速查

### 1. 委派运行器（`skills/codex-delegate/scripts/codex_run.py`）

| 子命令 | 默认沙箱策略 | 功能说明 |
| :--- | :--- | :--- |
| `status` | 只读探针 | 检查 Codex 启动器解析来源、代理 TCP 连通性（`proxy_url`、`proxy_reachable`）、CLI 版本号、默认配置与缓存路径。 |
| `start` | `read-only` | 通过 `--prompt-file` 或标准输入（`-`）启动新 `Codex Thread`；支持 `--fresh`、`--write`（默认隔离 Worktree）与 `--in-place`。 |
| `reply` | `read-only` | 续接已有 `Codex Thread`（指定 `<thread_id>` 或 `--last`），自动进入该线程未清理的隔离 Worktree 并强制沙箱边界。 |
| `fork` | `read-only` | 从已有 `<thread_id>` 分叉出全新的 `Codex Thread`（传入 `--write` 时默认创建全新的独立隔离 Worktree）。 |
| `review` | `read-only` | 执行代码缺陷与回归风险审查（支持 `--uncommitted`、`--base <branch>`、`--commit <sha>` 或经 `stdin`/`--prompt-file` 传入审查重点）。 |
| `adversarial-review` | `read-only`（`--fresh`） | 以审慎质疑视角审查架构假设、回滚隐患与边界漏测，要求精确到 `file:line`，支持 `--spec <path>` 逐项核对规范或决议。 |
| `cancel` | 进程组终止 | 向指定 `<run_id>` 的整个子进程组发送终止信号（`SIGTERM` $\rightarrow$ `SIGKILL`），并将 `meta.json` 标记为已取消。 |
| `cleanup` | Worktree 清理 | 按 `<run_id>` 或 `--all` 安全清理 `<cache_dir>/worktrees/` 下的临时 Git Worktree，不影响主工作区。 |

```bash
RUNNER="skills/codex-delegate/scripts/codex_run.py"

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

# 在隔离 Git Worktree 中执行授权的代码修改（主工作区保持干净，便于先审 Diff）
python3 "$RUNNER" start --cwd . --write --prompt-file task.md

# 常规代码审查与对照决议简报的 --fresh 对抗式审查
python3 "$RUNNER" review --cwd . --uncommitted
python3 "$RUNNER" adversarial-review --fresh --cwd . --spec resolution_brief.md --base main

# 取消正在运行的后台任务，或清理已结束的临时 Worktree
python3 "$RUNNER" cancel <run_id>
python3 "$RUNNER" cleanup --all
```

### 2. 圆桌控制器（`skills/codex-roundtable/scripts/roundtable_ctl.py`）

| 子命令 | 功能说明 |
| :--- | :--- |
| `init` | 在当前 `Conversation` 初始化三桶圆桌台账（`ledger.json` 与 `ledger.md`）。 |
| `show` | 单次调用恢复完整台账摘要（在 `/compact` 压缩上下文后可立即找回全部讨论状态）。 |
| `update` | 更新活跃 `Codex Thread` ID、累计输入 Token 水位，以及三桶条目（已核实事实、可证伪主张、规范性权衡与锁定决策）。 |
| `rotate-check` | 检查是否因重大议题切换或累计输入达 $\ge$ 1,000,000 Token 需要轮换新 `Codex Thread`，并输出精简种子摘要。 |
| `spawn` | 生成自包含 `handoff_brief.md`，并调用 `ConversationService` 新建独立圆桌 `Conversation`（不可达时优雅降级输出可复制提示词）。 |
| `resolve` | 生成定稿 `resolution_brief.md`，输出返回父 `Conversation` 的可点击 `conversation://` 链接及实现后 `--fresh` 审查命令。 |

```bash
RT_CTL="skills/codex-roundtable/scripts/roundtable_ctl.py"

# 原地初始化圆桌台账，或派生独立讨论 Conversation
python3 "$RT_CTL" init --topic "Worktree 隔离写策略设计"
python3 "$RT_CTL" spawn --topic "Worktree 隔离写策略设计" --question "对比自管 Git Worktree 隔离写入与原地直接修改的可观测性"

# 记录每轮事实、主张与 Token 水位，并检查是否建议轮换线程
python3 "$RT_CTL" update --roundtable-id <id> --codex-thread-id <tid> --increment-round --add-input-tokens 42000 --add-fact "codex_run.py 默认使用 start_new_session=True"
python3 "$RT_CTL" rotate-check --roundtable-id <id>

# 定稿生成 Resolution Brief 并获取回跳指令
python3 "$RT_CTL" resolve --roundtable-id <id> --decision "--write 默认在隔离 Git Worktree 中执行" --verify "python3 -m pytest -v"
```

---

## 安全护栏

- **探索与审查默认强制只读沙箱**：`start`、`reply`、`fork`、`review` 与 `adversarial-review` 默认显式注入 `read-only` 沙箱，不盲信本机 `~/.codex/config.toml` 的全局默认配置；禁止通过 `-c/--config` 篡改 `sandbox_mode`、`sandbox_permissions`、`approval_policy` 或 `dangerously_bypass*`，`--add-dir` 仅允许配合 `--write` 使用，且绝不暴露 `--dangerously-bypass-approvals-and-sandbox`。
- **写操作默认采用 `--write` 隔离 Worktree**：传入 `--write` 时默认在独立 Git Worktree 中执行修改并将路径记录在 `meta.json` 中，让你先审阅 Diff 再决定合并或丢弃；在非 Git 目录中调用 `--write` 若未显式附加 `--in-place` 会立即报错拒绝，防止静默直接改写文件。
- **标准输入 / 文件句柄传输提示词**：所有提示词均严格经由 `stdin` 或 `--prompt-file` 传递（不提供内联命令字符串参数），避免多行代码、引号、反引号与数学公式在 Shell 字符串拼接时发生转义损坏。
- **进程组原子回收**：每次调用均在独立会话进程组中启动子进程，`cancel` 或 `SIGINT`/`SIGTERM` 会连同整个子进程树一并终止，防止孤儿进程在后台空耗配额。
- **实现后强制 `--fresh` 全新线程审查**：圆桌定稿进入代码实现后，必须开启全新的 `--fresh` `Codex Thread` 对照 `Resolution Brief` 执行 `adversarial-review --fresh --spec <resolution_brief.md> --base <branch>`，杜绝共同设计线程自我审查的盲区。

---

## 领域词汇表与架构决策记录（ADR）

- **[GLOSSARY.md](GLOSSARY.md)**：项目统一语言（Ubiquitous Language）六大核心术语规范（`Conversation`、`Codex Thread`、`Neutral Brief`、`Backstage Cross-Check`、`Roundtable Ledger`、`Resolution Brief`）。
- **[架构决策记录（`docs/adr/`）](docs/adr/)**：
  - [ADR 0001 — 采用零依赖 CLI 伴生运行器替代同步 MCP](docs/adr/0001-cli-companion-over-sync-mcp.md)
  - [ADR 0002 — 强制执行证据门控的两轮幕后核验与全新线程实现后审查](docs/adr/0002-evidence-gated-roundtable-and-fresh-review.md)

---

## 运行测试

运行完整自动化测试套件（涵盖插件清单与领域约束、委派运行器、圆桌控制器及隔离临时 `$HOME` 安装/卸载/恢复测试）：

```bash
python3 -m pytest -v
```

---

## 开源协议

[MIT](LICENSE) © 2026 Shuieng
