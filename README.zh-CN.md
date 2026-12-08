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
    <a href="#5-秒看懂区别">效果对比</a> ·
    <a href="#快速开始">快速开始</a> ·
    <a href="#为什么用-antigravity-codex-plugin">痛点对比</a> ·
    <a href="#核心工作流">核心工作流</a> ·
    <a href="#系统架构">系统架构</a> ·
    <a href="#cli-速查手册">CLI 速查</a>
  </p>
</div>

---

## 5 秒看懂区别

Codex 钻代码、抠边界的硬实力极强，**但直接和它聊常常像在啃“写给另一个 AGI 看的加密电报”**；而只靠单一 AI 又容易变成“一个 AI 的独角戏”，顺情附和或漏看底层角落。`antigravity-codex-plugin` 让前台 Antigravity 替你在后台驾驭 Codex，先对照源码核验真假、筛掉误报，再用大白话把因果讲透。

<table>
<tr>
<th width="50%">直接硬啃 Codex（原生输出）</th>
<th width="50%">使用 <code>antigravity-codex-plugin</code>（前台核验 + 说人话）</th>
</tr>
<tr>
<td valign="top">

```text
is_meta_run_active: pid!=None short-circuits
runner_pid check post-child exit -> false
stale_running window; parse_events_jsonl
events_fallback w/o turn.completed bypasses
partial_output gate; also consider refactoring
arg parser in L420 for cleaner dispatch.
```

- 满屏符号与内部变量名，人肉解码极累
- 真 Bug 和没必要的风格挑刺混在一起
- 每轮都得自己手贴背景、路径和约束红线

</td>
<td valign="top">

**先说结论**：查出 **2 处真实可靠性隐患**（已逐行核验源码，顺手筛掉 1 条纯风格挑刺）：

1. **收尾瞬间会误报卡死**：子进程刚退出、外层脚本还在写结果的那几毫秒，状态检查直接跳过了包装进程 PID，导致正在正常落盘的任务被误标成 `stale_running`。
2. **截断日志漏打半成品警示**：走 `events.jsonl` 兜底恢复输出时，没检查是否有结束事件，中途断掉的内容会冒充完整结果放行。

*Codex 完整原始记录保留在 `last_message.md` 中可随时点开核查。*

</td>
</tr>
</table>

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

接着直接在任意 Antigravity `Conversation` 中用大白话交流即可——按当下场景自然切换协作模式：

| 协作模式 | 什么时候用 | 对话中直接这样说 |
| :--- | :--- | :--- |
| **轻量副驾排障**<br>`codex-delegate` | 顽固 Bug、高风险假设、改前快速找搭档挑刺 | *“这个重试 Bug 改了两次还没通，找个冷眼搭档深挖下根因，用人话给我讲清楚。”* |
| **隔离 Worktree 改代码**<br>`codex-delegate --write` | 委派重构或修复，同时保证主工作区一尘不染 | *“在隔离 Git Worktree 里重构调度循环，跑完测试把改动和风险讲给我听，确认后再合。”* |
| **背靠背三方圆桌**<br>`codex-roundtable` | 重要架构选型、复杂方案权衡、多模块排查 | *“这两个缓存方案拿不准，拉上 Codex 背靠背查完代码，把真实权衡摆出来我来拍板。”* |
| **失忆冷眼终审**<br>`adversarial-review --fresh` | 改动完成后对照决议找真隐患，杜绝自己审自己放水 | *“开一个全新的 Codex 线程对照决议文档审查当前改动，筛掉鸡毛蒜皮，只汇报真隐患。”* |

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

### 更新插件与订阅新版本

通过 GitHub 链接或本地克隆安装的插件**不会**在后台自动实时更新。升级到最新版本（不会丢失你在 Antigravity 中原有的启用/禁用设置）：

- **通过 `agy plugin install` 安装的用户**：重新运行 `agy plugin install https://github.com/yss-off/antigravity-codex-plugin` 即可直接覆盖升级。
- **通过 `install_local.sh` 安装的用户**：进入本地仓库目录运行 `git pull && ./scripts/install_local.sh install`（若使用 `--link` 软链模式，仅需 `git pull`）。
- **查看当前版本与订阅提醒**：运行 `agy plugin list` 可查看本机已安装版本号；在 GitHub 仓库右上角点击 **Watch → Custom → Releases**，每次发布新版本时都会自动收到提醒。

---

## 为什么用 `antigravity-codex-plugin`？

`antigravity-codex-plugin` 把两个**性格互补**的模型搭成班子——**擅长说人话、抓大局的前台 Antigravity 主帅 × 闷头深挖、冷酷较真的后台 Codex 特种兵**——实现真正的 **1 + 1 > 2**，并以零第三方依赖的工程底座保证这套配合稳定不翻车。

| 核心痛点 | 单 AI 独角戏 / 硬啃 Codex / 同步 MCP | 使用 `antigravity-codex-plugin` 之后 |
| :--- | :--- | :--- |
| **Codex 实力强但不说人话** | 直接看 Codex 输出满屏缩写黑话，还得人肉反复贴背景、写严密 Prompt | **前台人话操盘与双向转译**：对下替你把大白话补全成带路径与红线约束的精准指令；对上先核验源码筛掉假警报，再重构成“结论 → 日常因果 → 术语半句点破”的人话（附 `last_message.md` 原件兜底） |
| **一个 AI 的独角戏** | 单一模型容易盲从附和、漏看边缘代码，写完自己审自己放水 | **双模型性格互补闭环**：顽固 Bug 走轻量副驾挑刺（`codex-delegate`），重大权衡走盲态 2–3 子轨并行圆桌 + 单轮缺口补查（`codex-roundtable`），改完后强制失忆全新线程冷眼终审（`adversarial-review --fresh`） |
| **长任务强杀与黑盒焦虑** | 同步 MCP 3 分钟硬截断并刷爆主上下文；长耗时任务跑十几分钟毫无动静 | **异步进程组底座 + 进度透视**：无超时上限后台运行、`runs` 命令随时查实测步数与耗时、中断半成品显式打 `partial=true` 标签、≤ 8 KB 精简唤醒信封 |
| **改坏主分支与压缩失忆** | 写操作直接弄脏当前工作区；`/compact` 后丢失决议或堆砌重复矛盾编号 | **隔离 Worktree + 双语持久化台账**：`--write` 默认隔离在临时 Git Worktree；三桶 `Roundtable Ledger` 自动按 `D1:` 编号覆盖去重、线程轮换保留护栏范围并自动匹配中英文模板 |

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
| **极薄路由规则** | `rules/AGENTS.md` | 严格控制在 ≤ 3 非空行（无 YAML 头），将显式委派、轻量副驾挑刺与三方圆桌路由至双模型异步插件。 |
| **异步委派技能与运行器** | `skills/codex-delegate/` | 负责前台补全与核验转译，并通过 `scripts/codex_run.py` 管理 `Codex Thread`、`runs` 进度、隔离写操作与代码审查。 |
| **三方圆桌技能与控制器** | `skills/codex-roundtable/` | 负责分档盲态并行调研，并通过 `scripts/roundtable_ctl.py` 维护双语三桶 `Roundtable Ledger`、独立会话派生与 `Resolution Brief`。 |

---

## CLI 速查手册

<details>
<summary><b>1. 委派运行器（<code>skills/codex-delegate/scripts/codex_run.py</code>）— 9 个子命令与示例</b></summary>

<br>

| 子命令 | 默认沙箱 | 功能说明 |
| :--- | :--- | :--- |
| `status` | 只读探针 | 检查 Codex 启动器解析链、代理 TCP 连通性（`proxy_url`、`proxy_reachable`）、版本号、默认配置与缓存路径。 |
| `runs` | 只读探针 | 查看运行中或最近任务进度（`runs [run_id]`、`--active`、`--last`、`--limit N`、`--json`），汇报已跑时长、完成命令数与 `partial_output` 标记。 |
| `start` | `read-only` | 通过 `--prompt-file` 或标准输入（`-`）启动新 `Codex Thread`；支持 `--fresh`（默认关闭 Codex 持久记忆，可传 `--with-memories` 开启）、`--write`（隔离 Worktree）与 `--in-place`。 |
| `reply` | `read-only` | 续接已有 `Codex Thread`（`<thread_id>` 或 `--last`），自动进入该线程未清理的隔离 Worktree 并强制沙箱边界。 |
| `fork` | `read-only` | 从已有 `<thread_id>` 分叉出全新独立 `Codex Thread`（`--write` 默认分配全新隔离 Worktree）。 |
| `review` | `read-only` | 代码缺陷与回归审查（支持 `--uncommitted`、`--base <branch>`、`--commit <sha>` 或经 `stdin`/`--prompt-file` 传入重点）。 |
| `adversarial-review` | `read-only`（`--fresh`） | 审慎质疑视角的架构、回滚与边界漏测审查，默认隔离持久记忆，要求精确 `file:line` 引用，支持 `--lang auto\|en\|zh`、`--spec <path>` 与 `--files <path>`（支持未跟踪文件）。 |
| `cancel` | 进程组终止 | 向指定 `<run_id>` 的整个子进程组发送 `SIGTERM` → `SIGKILL` 并标记 `meta.json` 为已取消（绝不覆盖已结束任务状态）。 |
| `cleanup` | Worktree 清理 | 按 `<run_id>` 或 `--all` 安全清理 `<cache_dir>/worktrees/` 下的临时 Git Worktree，不影响主工作区。 |

五个执行子命令均支持 `--reasoning-effort`（`none`、`minimal`、`low`、`medium`、`high`、`xhigh`、`max`、`ultra`）和 `--service-tier <tier>`。运行器透传请求值并记录在 `meta.json`。服务档位由 1–32 个 ASCII 字母、数字、下划线或连字符组成。`--service-tier` 与顶层 `-c service_tier=...` 二选一。请使用完整长选项或文档列出的短选项，如 `-m` 和 `-i`。

`--timeout <秒数>` 限制总运行时长。`--idle-timeout <秒数>` 在 stdout、stderr 均无新字节且本线程的 rollout 文件无新增内容时计空闲时间。两者都接受有限正数，默认关闭。超时退出码为 `124`，`runs --json` 显示原因 `wall` 或 `idle`。取消优先于超时。

`CODEX_DELEGATE_MAX_SANDBOX` 接受 `read-only` 或 `workspace-write`。设为 `read-only` 时拒绝 `--write`、`--in-place` 和 `--add-dir`，只读续接仍可复用已有 Worktree。取消设置该变量即可移除上限。配错时可用 `status` 查看，也可继续使用 `runs`、`cancel` 和 `cleanup`。`CODEX_DELEGATE_MAX_INLINE_BYTES` 设置默认内联回复字节上限（`--max-inline-bytes` 优先；默认 `8192`，必须为正整数）。

`status` 离线读取 `$CODEX_HOME/models_cache.json`，在 `model_catalog` 中显示可见模型及其能力。`CODEX_HOME` 默认为 `~/.codex`。缓存不可用时，目录会显示配置中的模型（如有）和降级原因。运行器在子进程环境中清除继承的 `CODEX_THREAD_ID` 和 `CODEX_SESSION_ID`，并设置 `NO_COLOR=1`。

`last_message.md`、`stderr.log` 和运行器诊断会遮蔽代理凭据。`events.jsonl` 保存原始事件，`prompt.txt` 保存提交的提示词，请在本地保管这两份文件。

```bash
RUNNER="$HOME/.gemini/config/plugins/antigravity-codex-plugin/skills/codex-delegate/scripts/codex_run.py"

# 环境就绪预检与运行中任务进度查看
python3 "$RUNNER" status
python3 "$RUNNER" runs --active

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
| `init` | 在当前 `Conversation` 初始化三桶圆桌台账（`ledger.json` + `ledger.md`，支持 `--lang auto\|en\|zh`）。 |
| `show` | 单次调用恢复完整台账摘要（跨 `/btw` 升级与 `/compact` 均支持会话 ID 别名自动寻址）。 |
| `update` | 更新活跃 `Codex Thread` ID、真实上下文占用（`--context-tokens`/`--context-window`）或净增量 Token（`--add-net-input-tokens`）与三桶条目（支持 `D1:`/`H1:` 按编号原地覆盖更新）。 |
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
python3 "$RT_CTL" resolve --roundtable-id <id> --decision "D1: --write 默认在隔离 Git Worktree 中执行" --verify "python3 -m pytest -v"
```

</details>

<details>
<summary><b>3. 环境要求与安全护栏</b></summary>

<br>

**环境要求**
- 安装 **OpenAI Codex CLI**（`@openai/codex`）并完成登录。运行器依次查找 `$CODEX_BIN`、`~/.local/bin/codex`（含本地代理封装脚本）、NVM 中最新的 `@openai/codex` 和系统 `PATH`。在 macOS 上，最后查找系统及用户 Applications 目录内的 `Codex.app`。
- **Python 3.9+**（纯标准库实现，零第三方 `pip` 运行时依赖，GitHub Actions 实测覆盖 Python 3.9–3.13）。
- **Git**（用于代码库审查及 `--write` 隔离 Worktree 创建）。

**安全护栏**
- **探索与审查默认强制只读沙箱**：`start`、`reply`、`fork`、`review`、`adversarial-review` 显式注入 `read-only` 沙箱，拒绝通过 `-c/--config` 篡改沙箱或审批策略，`--add-dir` 仅限配合 `--write`，绝不暴露 `--dangerously-bypass-approvals-and-sandbox`。
- **写操作默认隔离 Worktree**：`--write` 默认在独立临时 Git Worktree 中修改并登记于 `meta.json`，非 Git 目录未显式附加 `--in-place` 会立即报错拒绝。
- **标准输入 / 文件句柄传参**：所有提示词均经由 `stdin` 或 `--prompt-file` 传输，避免多行代码、引号与公式在 Shell 拼接时损坏。
- **进程组原子回收**：子进程运行在独立会话进程组（`start_new_session=True`），`cancel` 或中断信号会完整清理整棵进程树。
- **实时观测与 Codex 桌面端可见性**：运行期间 `thread_id`、`progress` 进度计数与非致命 `warnings` 会实时写入 `meta.json`（原始事件流写入 `events.jsonl`）。由于 Codex 桌面端侧栏默认过滤无头批处理 `codex exec`（`source='exec'`），如需在服务器终端查看或接管，请运行 `codex resume --include-non-interactive` 或 `codex resume <thread_id>`。

</details>

---

## 文档、社区与协议

- **领域词汇表**：[GLOSSARY.md](GLOSSARY.md) — 定义六大核心统一语言术语（`Conversation`、`Codex Thread`、`Neutral Brief`、`Backstage Cross-Check`、`Roundtable Ledger`、`Resolution Brief`）。
- **架构决策记录**：[docs/adr/](docs/adr/) — [ADR 0001](docs/adr/0001-cli-companion-over-sync-mcp.md)（零依赖 CLI 伴生运行器）、[ADR 0002](docs/adr/0002-evidence-gated-roundtable-and-fresh-review.md)（证据门控幕后核验与 `--fresh` 审查）与 [ADR 0003](docs/adr/0003-pair-complementary-models-with-foreground-human-mediation.md)（双模型性格互补与前台人话中介）。
- **版本与社区指南**：[更新日志（CHANGELOG.md）](CHANGELOG.md) · [贡献指南（CONTRIBUTING.md）](CONTRIBUTING.md) · [安全策略（SECURITY.md）](SECURITY.md)
- **自动化测试**：运行 `python3 -m pytest -v`（GitHub Actions 自动覆盖 Python 3.9、3.11、3.12 与 3.13 测试矩阵）。
- **开源协议**：[MIT](LICENSE) © 2026 Shuieng
