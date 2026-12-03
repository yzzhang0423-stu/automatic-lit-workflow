# automatic-lit-workflow

[English](README.md) | **简体中文**

**automatic-lit-workflow** 是一个用于执行完整文献调研的 Claude Code 插件（安装名为 `lit-workflow`，命令形如 `/lit-workflow:*`），从一句话的研究方向出发，最终生成经过核验的阅读计划。整个流程沿引文图谱推进，仅使用开放数据源，并在每个步骤结束后由你确认放行。

本插件面向**生物医学 × AI** 选题设计（例如结合临床问题的医学影像方法），但整套流程适用于 OpenAlex 与 Semantic Scholar 覆盖的任何学科领域。

## 工作机制

- **由 Claude（你的主会话）统筹协调。** 它负责推进各个步骤、阅读证据并提出建议，最终决策权始终归你。
- **子代理（subagent）承担细粒度任务。** 四个 Sonnet 研究子代理从不同角度扫描研究方向；Haiku 子代理负责筛选摘要、带原文引述地提取字段以及核查事实。它们仅读取缓存的批次文件，并受严格的工具调用预算约束。
- **所有 API 调用均由脚本执行**（`bin/litwf`）。每次调用都带有速率限制、缓存、重试与费用统计，报告中的每个数字均可溯源。
- **Gemini 交叉核验。** 它在预设检查点开展独立盲审，其返回的每个文献标识符都必须先通过核查才能采用。
- **每个阶段出口都需你批准。** 每个步骤均以脚本化门控（`litwf gate`）收尾。需要你拍板的事项（研究方向、锚点文献、种子文献、边界文献、Zotero 推送）都会写入项目状态；缺少你的确认，流程不会继续推进。

## 流程总览（步骤 0–7）

| 步骤 | 命令 | 执行内容 | 需由你决定 |
|---|---|---|---|
| 0 | `/lit-workflow:lit-setup` | 检查所有数据源、密钥、令牌、配额与 MCP 注册状态，并报告各项失败时的降级方案 | 如有需要，补全或修正密钥 |
| 1 | `/lit-workflow:lit-scoping <your research direction>` | 澄清研究问题 → 4 个并行研究子代理调研 → 附增长指标的真实文献 → 引文核查 → 关键事实核查 → 方向图谱 → 聚焦检索 → Gemini 审阅 → 含 5–10 篇已核查锚点文献的调研方案 | 选定研究方向；对照原文逐篇核对锚点文献 |
| 2 | `/lit-workflow:lit-seeds <project>` | 解析锚点文献 → 滚雪球引文图谱（OpenAlex + Semantic Scholar 引文边、iCite） → 三条排序轨道 → Haiku 摘要筛选 → 附原文引述的字段提取，配合 Gemini 盲审 G1 → 硬性核查（实际打开代码与数据链接） → 四路前人工作排查，配合 Gemini G2 → 获取全文 → 2–3 篇已核查种子文献 | 抽检 10% 的筛选结果；确认种子文献 |
| 3 | `/lit-workflow:lit-network <project>` | 从种子文献扩展（最多 3000 个节点） → 基于文献耦合（bibliographic coupling）与共被引（co-citation）执行 Louvain 聚类 → 至多 3 条主脉络及时间线 → 静态 `network.html` 图谱 | 为聚类命名；确认 `lineage.md` |
| 4 | `/lit-workflow:lit-verify <project>` | 总表（≤ 250 篇文献） → 预印本到正式发表版本映射 → 引文核查（Scholar Sidekick）、对照 Crossref/arXiv 校验字段、开放获取检索 → `audit_report.md` 与修正后的 `master.bib` | 裁定可疑条目 |
| 5 | `/lit-workflow:lit-screen <project>` | 按六条快速调研规则将所有文献归类为 core / related / background / exclude → 为 10–20 篇核心文献生成研究空白表 | 裁定边界文献 |
| 6 | `/lit-workflow:lit-zotero <project>` | 按 DOI/arXiv/PMID 为你的 Zotero 文献库建索引 → 生成推送方案 → 写入 `lit-workflow/<project>/core\|related\|background` 并附笔记 → 回读确认 | 确认推送方案的指纹 |
| 7 | `/lit-workflow:lit-reading <project>` | Claude 与 Gemini 各自独立撰写大纲 → 脚本比对差异 → 生成阅读计划、笔记目录与灵感日志 | 裁定两份大纲的分歧点 |
| – | `/lit-workflow:lit-status [project]` | 项目列表、当前阶段、待你作出的决定、当前启用的降级方案、费用消耗 | – |

每个项目都是一个本地 git 仓库（通过 `litwf commit` 提交，绝不推送到远端），每个步骤对应一个子目录：

```
<project>/00_protocol  01_scoping  02_seeds  03_network  04_library  05_screen  06_zotero  07_reading
```

### 内置可靠性约束

- **引文核查仅确认文献身份。** 只核实标识符存在、未被撤稿且与所指论文一致，从不评判论文主张本身。
- **锚点文献由你亲自核对。** 在你将 `00_protocol/anchor_check.md` 中的每篇锚点文献对照原文标记为 `verified` 之前，步骤 2 无法启动。
- **每项提取结果都附原文引述。** 步骤 2 中的字段取值必须有最多三句来自原文的逐字引述作为依据，且所有数值与类别都必须出现在这些引述中。
- **绝不直接轻信 Gemini 返回的标识符。** 测试表明，自由文本回答中的文献标识符错误率为 10–25%（附带规定参考表时可降至 1% 以下），因此每个标识符都必须经过 claims 模式核查。
- **Zotero 写入操作设有边界隔离。** 插件仅在你确认方案后向其专属合集（collection）写入内容；去重依赖自身索引，绝不使用 Zotero 的模糊搜索；删除操作仅移入回收站，且只针对本流程创建的条目。

## 安装

### 1. 添加插件市场并安装

在 Claude Code 中运行：

```text
/plugin marketplace add yzzhang0423-stu/automatic-lit-workflow
/plugin install lit-workflow@automatic-lit-workflow
```

开启新会话。运行 `claude plugin details lit-workflow@automatic-lit-workflow` 应能看到 9 个 skill 和 4 个 agent。插件文件安装在 `~/.claude/plugins/cache/automatic-lit-workflow/lit-workflow/<version>/` 下（下文统称为 `<plugin dir>`）。

### 2. Python 环境

需要 Python ≥ 3.11，并安装 `httpx` 与 `numpy`。`litwf` 启动器按以下顺序查找解释器：首先是 `$LITWF_PYTHON`，其次是 `~/.config/lit-workflow/venv` 中的虚拟环境（venv），最后是系统 `python3`。最简配置方式：

```bash
python3 -m venv ~/.config/lit-workflow/venv
```

```bash
~/.config/lit-workflow/venv/bin/pip install httpx numpy
```

### 3. 密钥配置

从模板创建 `~/.config/lit-workflow/keys.env` 并限制访问权限：

```bash
mkdir -p ~/.config/lit-workflow && curl -fsSL https://raw.githubusercontent.com/yzzhang0423-stu/automatic-lit-workflow/main/config/keys.env.example -o ~/.config/lit-workflow/keys.env && chmod 600 ~/.config/lit-workflow/keys.env
```

随后填入各项密钥：

| 密钥 | 用途 | 获取方式 |
|---|---|---|
| `OPENALEX_API_KEY` | 步骤 2–4（必需） | 在 [openalex.org](https://openalex.org) 账号下获取免费密钥（每日约 1 美元的查询额度；典型项目约消耗 0.25 美元） |
| `ASTA_API_KEY` | Semantic Scholar REST 与 Asta MCP（强烈推荐） | [Semantic Scholar API 密钥申请表](https://www.semanticscholar.org/product/api)（Ai2；限非商业科研用途） |
| `ZOTERO_API_KEY`, `ZOTERO_USER_ID` | 步骤 6 | [zotero.org/settings/keys](https://www.zotero.org/settings/keys)（个人文献库，需读 + 写权限；user ID 显示在同一页面） |
| `NCBI_API_KEY` | PubMed（可选；可提高速率上限） | [NCBI 账号设置](https://www.ncbi.nlm.nih.gov/account/settings/) |
| `S2_API_KEY` | 可选；已设置 `ASTA_API_KEY` 时无需配置 | 同上述申请表 |
| `CONTACT_EMAIL` | 可选；用于加入 Crossref/NCBI 的“polite pool”（礼貌请求池） | 填写你自己的邮箱地址 |

密钥仅由 `scripts/litwf/common/config.py` 读取，绝不会被打印、写入项目目录或进入对话上下文。

可选凭据：
- **Scholar Sidekick**（引文核查）无需密钥即可使用。申请免费密钥可提高速率上限，保存至 `~/.config/scholar-sidekick/api_key`。
- **OpenReview**：请在终端自行运行 `litwf openreview-login`。命令会提示输入密码，并保存一个有效期约一天的令牌（token）。密码绝不经由 Claude 传递。

### 4. MCP 服务器（推荐）

`/lit-workflow:lit-setup` 会提供自动配置选项；也可以手动执行：

```bash
"<plugin dir>/bin/litwf" register-mcp           # 试运行：只显示将要添加的内容
"<plugin dir>/bin/litwf" register-mcp --apply   # 先做带时间戳的备份，再写入 ~/.claude.json
```

该命令会注册 **Asta**、**Scholar Sidekick**，以及在 PATH 中存在 [`zotero-mcp`](https://github.com/54yyyu/zotero-mcp)（或已通过 `LITWF_ZOTERO_MCP` 指定其路径）时一并注册 **Zotero**。

### 5. Gemini 交叉核验（可选但推荐）

安装官方 [Gemini CLI](https://github.com/google-gemini/gemini-cli)，确保 `gemini` 已加入 PATH 且完成登录，插件会自动识别。相关配置位于 `config/limits.toml` 的 `[gemini]` 节：

- `backend = "auto"`：官方 CLI 对应 `gemini-cli`。`agy-ask` 对应接受 `-n -m <model> <prompt>` 参数的 Antigravity 封装器，且仅该后端支持长耗时 `deep` 调研模式。
- `cli_model = ""`：官方 CLI 使用的模型；留空则沿用 CLI 默认值。
- `LITWF_GEMINI_CMD=/path/to/cmd`：覆盖所调用的命令。

不配置 Gemini 时流程仍可正常运行，相应审阅步骤会被跳过并记录为降级项。

### 6. 环境检查与首个项目

```text
/lit-workflow:lit-setup
/lit-workflow:lit-scoping <describe your research direction or background>
```

## 配置

| 环境变量 | 默认值 | 用途 |
|---|---|---|
| `LITWF_PROJECTS` | `~/lit-workflow-projects` | 项目创建目录 |
| `LITWF_HOME` | `~/.config/lit-workflow` | 存放密钥、令牌、缓存及可选 venv |
| `LITWF_PYTHON` | （见上文） | `litwf` 使用的 Python 解释器 |
| `LITWF_GEMINI_CMD` | PATH 中的 `agy-ask` 或 `gemini` | Gemini 调用命令 |
| `LITWF_ZOTERO_MCP` | PATH 中的 `zotero-mcp` | 供 `register-mcp` 使用的 Zotero MCP 可执行文件 |

可调参数位于 `config/` 目录下：`limits.toml`（图谱规模、筛选批次大小、核心文献集规模、Zotero 合集名称、预算）、`sources.toml`（速率限制、鉴权、降级策略）以及 `venue_tiers.toml`。

## CLI 参考

各 skill 会代为调用 `bin/litwf`，你也可以直接运行：

```text
litwf doctor [--reset-breaker]          环境健康检查
litwf register-mcp [--apply]            注册 asta / zotero / scholar-sidekick MCP 服务器
litwf init "<project name>"             新建项目
litwf status [project]                  查看项目进度
litwf gate <project> --step 1-7         出口门控
litwf stage|decide|pending|degraded     阶段、你的决定、待办问题、降级记录
litwf commit <project> "<msg>" [--wip]  git 提交工作区（门控未通过时拒绝，除非加 --wip）
步骤 1  metrics, refs, refs-list, ids, audit, gemini-claims, gemini deep|critique
步骤 2  seed-anchors, snowball, rank, screen-batches|merge|agree, fulltext, extract-batches|merge,
         hard-checks, shortlist, precedent, gemini-dispose, seeds-final
步骤 3  expand, cluster, render-network
步骤 4  library, verify, field-check <file.bib>
步骤 5  screen-sheet, screen-check
步骤 6  zotero-index, zotero-plan, zotero-push, zotero-trash
步骤 7  reading-pack, reading-compare, reading-plan
其他    peek <file>, tokens, openreview-login
```

运行 `litwf <command> -h` 可查看任意子命令的参数说明。

## 仓库结构

```
.claude-plugin/   plugin.json, marketplace.json
skills/           9 个 skill（每步一个 + 状态查看），含模板
agents/           scoping-researcher (Sonnet); abstract-screener, field-extractor, fact-checker (Haiku)
bin/litwf         CLI 启动器
config/           sources.toml, limits.toml, venue_tiers.toml, keys.env.example
scripts/litwf/    common/ (config, fetch, state, ledger, ids), sources/, setup/, scoping/, seeds/,
                  network/, verify/, screen/, zotero/, reading/, gate.py, gemini.py, status.py
tests/            离线单元测试与测试数据
```

## 测试

```bash
PYTHONPATH=scripts ~/.config/lit-workflow/venv/bin/python -m unittest discover -s tests/unit
```

所有测试均离线运行：测试框架会拦截一切 HTTP 请求。

## 数据源使用条款

- **Ai2 Asta / Semantic Scholar**：仅限非商业科研用途；每个端点每秒最多 10 次请求。
- **OpenAlex**：采用 CC0 协议数据。免费密钥设有每日额度，脚本会在额度耗尽前自动暂停。
- **arXiv**：每 3 秒 1 次请求。若遇到 HTTP 403，本次运行将停止调用 arXiv 并降级至 OpenAlex / Semantic Scholar。
- **OpenReview**：不绕过任何验证页；仅使用由你自行获取的令牌进行鉴权读取。
- 运行本流程时，请遵守各数据提供方的使用条款。

## 当前状态与注意事项

- 0.8.0 版本为首个公开发布版本。整套流程已在一个真实的医学影像 × AI 选题上完成端到端运行，并通过全部七道门控。
- 步骤 2 的启发式规则（生物医学领域过滤、种子语法、数值依据校验）针对生物医学 × AI 调优；用于其他领域时，可能需要在 `config/limits.toml` 中作出调整。
- 由大语言模型（LLM）驱动的流程仍然需要你的把关：门控机制确保由你而非模型来决定什么算作有效证据。

## 许可证

[MIT](LICENSE)
