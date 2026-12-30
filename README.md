# flomo-note

> 极简云端卡片笔记技能 — 把网页、文章、想法整理成一条条 flomo memo，直接写入云端账号。

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/shushuzn/flomo-note/actions/workflows/ci.yml/badge.svg)](https://github.com/shushuzn/flomo-note/actions/workflows/ci.yml)

---

## 项目是什么

flomo-note 是一个 AI 辅助的云端笔记技能，用于将看到的好内容高效沉淀为 **flomo 云端卡片**。

- **卡片形态** = 一行标签段 + 概念名称行 + 正文，一事一卡、标签聚合
- **本地不落盘**：笔记只存在于 flomo 云端账号，本地仅存放技能文档与工具脚本
- **流程机械化**：抓取 → 验证 → 提炼 → 定标签 → 查重 → 写作 → 自检并写云 → 复盘；其中验证/核对/查重/复盘由流程闸门脚本强制留痕，漏做无法通过自检

---

## 规则在哪（本文件不复述）

规则只有三份，分工明确：

| 文件 | 管什么 |
|------|--------|
| `AGENTS.md` | 项目总则：顶层目标与全局不可变约定（8 条） |
| `SKILL.md` | 执行细则**唯一源**：卡片格式（H14–H16）、标签（H17/H18）、概念名判据（H6b/H6d）与「材料不是概念时提取概念」（H6c）、流程与硬限 H1–H28 |
| `ENVIRONMENT.md` | 环境事实：平台、路径、token 来源、代理与推送通道、取件通道 |

本文件只讲「是什么、怎么跑、控制台怎么用」。**判据与硬限一律以 `SKILL.md` 编号为准**，
不要在这里补一份摘要——历史上这份摘要就分叉过：README 的旧版核心约定 6 条 vs `AGENTS.md` 8 条，
卡片格式段也缺概念名判据，按它写卡会被质检拦。

---

## 快速开始

### 环境准备

```bash
# 克隆仓库
git clone https://github.com/shushuzn/flomo-note.git
cd flomo-note

# 配置 MCP token（本地文件，已 gitignore 不入库）
# 结构见 scripts/flomo_client.py 的 load_token()：mcpServers.flomo.headers.Authorization
cat > .mcp.json <<'JSON'
{"mcpServers":{"flomo":{"url":"https://flomoapp.com/mcp",
  "headers":{"Authorization":"Bearer fmcp_xxxxx"}}}}
JSON
```

> token 解析优先级：`.mcp.json` 优先，环境变量 `FLOMO_TOKEN` 仅作后备。**两处都没有时，所有脚本命令都会以非 0 退出并打印「未找到 flomo token」**——看到该提示即说明下面所有示例都还没到执行阶段。

### 执行写卡

发送链接给 AI 助手，助手按 9 步 SOP 执行：

1. **抓取** — `fetch_article.py` 取页并抽正文（webfetch 为主，SPA 补 curl）；抓回即读回全文
2. **验证** — 专业术语/机构/产品/模型简称必须 `search` 现查（阻塞；结果留痕 `verify.json`）。**先用环境自带的搜索工具；不可用时才用 `search_web.py` 兜底**（它按「查询词块是否真出现在结果里」判定这一路可信，不信就换下一个引擎）
3. **提炼** — 滤营销话术，留事实/数据/因果链
4. **定标签** — `tagcheck.py` 现采标签树，核存在性与严格两级 `#顶层/二级`（阻塞）
5. **查重** — `dedup.py` 关键词逐次现查；闸门另按标签簇整簇翻页比对概念名，同名即阻塞（批量轮次也逐条查）
6. **写作** — 按卡片格式写作
7. **自检并写云** — `publish.py --draft <草稿> --verify <留痕>` 一条链跑完闸门 → 质检 → 写云（只发一次）→ 写后复核；改既有卡加 `--update-id`（阻塞）
8. **复盘** — `dedup.py --id <本卡 id>` 定向复查近邻，`verify_card.py --show-body` 打全文做人读自查
9. **更新云端** — 改既有卡同样走这条链的 `--update-id <id>`（写前确认概念名、写后给覆盖差异）；标签改名用 `tag_rename`

---

## 项目结构

```
flomo-note/
├── SKILL.md / AGENTS.md / ENVIRONMENT.md   # 细则 / 总则 / 环境事实（三份各有唯一职责）
├── scripts/     # 工具：写卡流程、文档自检、控制台后端 —— 逐个职责见下表
├── tests/       # 回归用例 test_*.py，各自用 COVERS 声明它验的是哪些脚本，全离线
├── web/         # 项目控制台前端静态资源（index.html / styles.css / app.js）
├── .github/workflows/ci.yml   # 每次推送/PR 跑同一条 run_tests.sh（不配 secrets）
├── .gitignore                 # 忽略凭据、本机私有导出与现采缓存
└── README.md
```

> **树只说位置，职责只在下表**。此前树里给每个文件挂注释、表格里再写一遍职责，同一件事有两处描述——改一处忘另一处就会出现「树里说 A、表里说 B」，而没有任何检查会发现。现在文件清单的唯一事实源是下表。

> **工具在 `scripts/`，用例在 `tests/`**：判据是「它是不是交付物」——用例不进任何写卡流程，只用来验证流程脚本。混在一层里会让 `scripts/` 看不出哪些是入口，改脚本时也容易误以为用例也能直接跑进流程。

### 文档（唯一事实源）

| 文件 | 职责 |
|------|------|
| `SKILL.md` | 执行细则：卡片格式、标签规则、SOP 流程、硬限清单（H1–Hn）。**唯一细则源**，其他文档只引编号 |
| `AGENTS.md` | 项目总则：顶层目标与全局约定，不复制 SKILL 细节 |
| `ENVIRONMENT.md` | 环境事实：平台、路径、token 来源、代理与推送通道 |

### 写卡流程（按执行顺序）

| 文件 | 职责 |
|------|------|
| `cli_util.py` | 命令行契约的叶子层：`Opt`/`parse_options`（缺值 / 重复 / 未知三态分开报）、`int_arg`/`float_arg`（越界不夹取）、`cli_entry`（各脚本统一的失败出口，`errors=` 显式声明本脚本预期的失败类型）、`write_text`/`write_json`（同目录临时文件 + `os.replace` 原子写文本/JSON，失败保留旧文件并清理临时文件）、`read_json`/`read_json_dict`/`finite_float`（坏文件/非对象/非法数值安全返回空值）。**只依赖标准库、不 import 任何项目内模块**——纯本地脚本（如 `fetch_article.py`）因此不必牵出云端通道 |
| `memo_util.py` | 卡片签名 / 正文指纹 / 检索关键词 / 标签拆分的唯一实现（多处共用，改动影响面最大） |
| `net_util.py` | 出网通道的唯一实现：环境代理失败自动转直连，并判定「请求是否可能已发出」。抓取 / 写云 / 体检共用一份判据，避免「一个说通、一个说不通」 |
| `flomo_client.py` | flomo MCP 调用唯一入口：握手、协议发现、写后回读验收；读工具遇 5xx 退避重发，遇 429 自动退避 1 秒重试一次（与 5xx 三次额度独立计数，不会互相挤占），写工具不自动重发。**只管通道**：命令行解析在 `cli_util.py`、卡片语义在 `memo_util.py`，改这两层不必动它 |
| `server_fetch.py` | 远端服务器取页通道：本机被按出口 IP 拦（403/429）时，经 SSH 到自备机器先取原页、再走阅读器代理，返回正文并标注来源。凭据只放 `.workbuddy/remote_fetch.json`（已 gitignore），远端只读不落文件 |
| `fetch_article.py` | 取页并抽正文落 `_tmp/`：站内专用选择器优先、通用兜底，附带标题与字数。出网通道自动回退（见 `ENVIRONMENT.md`），403/429 且配好远端通道时改由 `server_fetch.py` 取页。抓到即开账；上一轮未关账时拒绝抓取（退出码 3），同批多链接用 `--batch`，纯备料用 `--no-ledger`；开账后打印跨轮待建清单，`--resume-backlog` 按同一来源一次续作全部待建对象，素材落盘成功后登记尝试次数与状态，坏来源跳过并继续找下一组、全部无效时汇总可复制清理命令；`--drop-backlog "名1,名2"` 移出无效条目（全命中 0，部分或全未命中 1） |
| `search_web.py` | 检索核验**兜底**通道（第 2 步；环境自带搜索可用时不用它）：逐路尝试引擎，按「查询词块是否真出现在标题/摘要里」判定这一路可信，不信即换下一路；全不信非 0 退出，绝不把空结果当「查过了」。`--engines sogou_wechat` 走搜狗微信搜索做公众号候选发现（免登录、免费），结果链接是 `/link` 跳转页，**不是微信正文直链**，不能当正文来源。`--json` 落原始结果与真实 `search_url` 供写 `verify.json`；`--import` 既收 JSON 结果数组，也收平台回包原始文本（自动提取 URL 与相邻行标题）直接落回执 |
| `source_hunt.py` | 只给主题词/术语时的自动取源（第 1 步检索分支）：`search_web` 现搜 → 按结果顺序逐条真抓、抽正文 → 只收「术语词块出现在正文且长度过阈」的那条 → 落 `_tmp/` 并开账。`--engines` 可指定发现入口（如 `sogou_wechat`），但搜狗微信结果仍是跳转页，抓不到正文就记原因换下一条。全不过则非 0 并逐条点名被否原因，**不把检索推回用户** |
| `netdoctor.py` | 出网通道体检：逐通道真发请求并给出下一步命令，替代手写 `curl -x` 猜端口 |
| `tag_index.py` | 标签按顶层现采的唯一实现：`tag_tree` 封顶 1000 条而全库已过千，判定路改为逐顶层 `prefix` 取（每簇完整返回），`prefix` 区分大小写、`tag_search` 不敏感故取空时复核写法。`tagcheck` / `sop_gate` / `scan_truncated` 共用；标签搜索内存缓存与落盘缓存均按两小时过期，`invalidate_caches()` 当场清空两层；缓存读写对坏结构/坏时间戳按未命中并在写入时自愈，并发取顶层的缓存读改写加进程内锁串行化 |
| `tagcheck.py` | 标签树现采 + 存在性 / 严格两级 / 同顶层兄弟二级 / 只差空白·全半角·大小写的近义名（判据同写前闸门；按顶层取，簇自身取不全即非 0 退出） |
| `mcp_contract.py` | 核对 `flomo_client.FLOMO_MCP_TOOLS` 与云端 `tools/list` 是否一致：工具集合、每个工具的参数名、必填项三样逐项比，有漂移非 0 退出。抄本是给外部审计看的事实来源，服务端加参数/去工具时它不会自己变（`additionalProperties: false` 下照旧抄本传参会被拒），改完抄本就跑它 |
| `legacy_audit.py` | 旧卡体检（第 10 步）：按标签簇或点名 id 取全文，跑当前细则与「事件名 / 人名题」两条干部判据；输出按「本轮卡 / 存量事件名 / 存量人名 / 存量格式」分层（本轮 id 默认取最近一次建卡关账，也可用 `--current` 指定），有待修退出 1；`--tag` 按日期游标分页（单页上限 50），`--end-date YYYY-MM-DD` 只扫该日（含）之前便于分段续扫，截止日内命中超 `--limit` 时提示调大 `--limit` 而非重复同日期命令；`--auto-page` 按 `--limit` 自动按日期游标续扫到穷尽，同日超单页仍标 `[截断]` 退出 2；达到 `--limit` 仍未扫完或同日超单页游标无法前进会提示 `[截断]` 并退出 2，有待修优先退出 1，完整且干净退出 0，据此当轮修卡（H22b）。存量格式支持 `--fix-preview` 只读查看机械修复清单（缺「要点：」、粘连要点、加粗/斜体/删除线/反引号、水平分隔线、裸状态行），`--fix-apply --confirm-fix` 才写云并逐张回读验收，修后新增或未减少 ERR 的改动整体回退；单卡写异常不中断整批，任意异常按请求未发出/状态未知分类并提示先回读、禁止重发 |
| `dedup.py` | 查重执行器：每个关键词单独调一次、id 去重后分批取全文；全文取用前先按「概念签名 + 标签」聚合候选并按查询相关度排序、同组先取代表，同一 id 跨关键词或标签命中只打印首份快照并标已见跳过数，检索按日期游标分页取满 `--limit`（单页上限 50），同日游标无法前进时标注截断并告警；`--tag` 按卡片 tags 精确过滤，非本标签的模糊命中剔除并在抬头报过滤条数、不占 `--limit`；`--id` 走复盘路、`--ids` 点名读全文 |
| `postcheck_util.py` | 复盘凭证（第 10 步）：`dedup.py --id` 成功结束时落一条，`exit_confirm.py` 关账时逐张核对本轮 `--published`，缺凭证即拦；凭证 24 小时过期，坏文件、非对象结构或非数字时间戳不冒充已跑，落盘原子写 |
| `sop_gate.py` | 流程闸门：代跑标签核对 / 查重两路 / 复盘三路，校验验证留痕，全过后落带正文指纹的凭证；全文/整簇缓存结构损坏或时间戳非法按未命中，写缓存与凭证均原子落盘 |
| `receipt_util.py` | 检索回执（`.workbuddy/search_receipts.json`）：`search_web.py` 每跑一次把查询词、引擎与结果地址记一条，平台搜索用 `--import` 记入同一份。写卡与退出时 `search_url` 必须能在有效期内（默认 24 小时）的回执里找到——手填一个猜得到的文档页地址也能抓得到、页面里也有那个词，光靠 HTTP 校验挡不住；非对象条目/坏 `results`/非数字 `ts` 跳过不崩，过期提示按最近一条回执计，落盘原子写 |
| `exit_confirm.py` | 轮次关账闸门，两种出口：退出须交对象清单、搜索记录、查重输出、理由四样，缺一即非 0；建卡传 `--published "id,…"` 直接关账。`--defer` 把本轮未建完对象记入跨轮待建清单，`--done` 移除已完成对象。未关账的素材会拦住下一次抓取 |
| `incident.py` | 整改台账：open 登记现象与违反条款 → fix 绑定真实 commit＋用例＋验证命令 → verify 真跑取退出码 → close 闭环；`gate` 供推送前拦「改了没验」「验了没闭环」 |
| `report_check.py` | 报告环节的闸门：按账本 `--published` 的 id 回读云端，对账逐卡明细条数、id／概念名／标签／字数与说明段长度，不过即非 0——防「卡片全对、报告漏发半句」；`--preflight` 只跑本地格式/句长/PS/说明段预检，不读账本与云端；`--skeleton --url <链接>` 按账本已建卡与云端元数据生成报告骨架（`--out` 落盘并打印下一步预检/正式校验命令），占位句未补全不得过预检；`--report <文件>` 与 `--text` 二选一；互斥参数组合与报告/回复文件读写失败均明确报错返回 1；骨架与 `--emit` 定稿经 `cli_util.write_text` 原子写入，失败保留旧文件并清理临时文件；下一步命令里的文件路径与 URL 经 shell 引用（含空格路径可直接复制执行） |
| `round_ledger.py` | 抓取轮次的开/关账本（`.workbuddy/rounds.json`）：`fetch_article` 开账、`exit_confirm` 关账，`pending()` 给拦截文案；同目录维护跨轮待建对象清单（`object_backlog.json`），按来源 URL 分组续作并记录 `attempts` / `last_attempt` / `state`；重复登记同名条目时用非空的新 `url` / `article` 覆盖旧值（空值不抹已有值），保留 `attempts` / `last_attempt` 并退回待处理。测试可用 `FLOMO_ROUND_LEDGER` 指到临时文件 |
| `validate_memo.py` | 文本质检（格式、标签、来源、载体、题库语境、字数）+ 闸门凭证校验；对外提供返回独立快照的 `inspect_content` / `inspect_gate`，调用方不读写其模块级 `ERR/WARN` |
| `publish.py` | 写云一条链：闸门 → 质检 → 建卡（只发一次）/ 覆盖（写前比对概念名 + 落改前快照）→ 机器项复核 → 覆盖差异。`--update-id` 之外也接受 `--anchor-id` 透传闸门（覆盖默认等同 `--update-id`，冲突拒绝）；`lost_points` 同时用新要点整条正文作候选，多分号长要点追加事实不再误报整条消失。**多张卡走 `--batch <清单>`**：逐行 `草稿 | 留痕 | 覆盖 id | rename`，先全过预检（含覆盖对象身份，id 抄错在此拦下）、任何一张不过则一张都不写，再逐张写入并复核，id、字数、逐张人读命令由汇总与收尾给出；同批稿件先互相核对——两张卡出现同一整行（去标点后 ≥10 字）直接判错、一张都不写，字面重合偏高的卡对只提示（= 串位的两道机械防线，H11③ 因此不必只靠记性） |
| `verify_card.py` | 写云后回读全文，做 H11 里可机械判的那部分（形态、占位符、净字符数），并列出脚本判不了的两项；`--draft <草稿>` 按写路径同口径逐字比对，`--show-body` 打印全文供人读 |
| `cleanup.py` | 收尾强制清理残留（文件与目录），跨进程共用一份基准时刻 |
| `retire.py` | 卡片退场：逐张取全文核对后覆盖为 `#待清理` 骨架（原概念名 + 原标签原字数），全文落 `_tmp/retire_backup/`；用户在 App 按该标签批量删除（技能侧无 `memo_delete`）。`--ids` / `--file` 给清单，`--manifest`（id/概念名/字数/标签）给已清空的卡补骨架，`--dry-run` 只看计划 |

### 控制台脚本

| 文件 | 职责 |
|------|------|
| `serve_console.py` + `web/` | 本地服务 + Claude 风格前端（云端笔记 / 标签 / 参考 / 能力）；请求须带本机 `Host`、带 `Origin` 时须同站（防 DNS 重绑定与跨站写） |
| `console_cloud.py` | 云端访问层：读 / 写两套白名单、全部已接能力、通用只读执行、字段精简、写路径的两道闸门与回读验收；格式/闸门校验走 `validate_memo` 的隔离快照接口 |
| `console_data.py` | 读仓库：解析技能文档与脚本清单（工具在 `scripts/`、用例在 `tests/`，配套关系跨目录核），产出统计字段 |

### 文档与治理

| 文件 | 职责 |
|------|------|
| `covers.py` | 「脚本有没有用例」的唯一解析：读用例里的 `COVERS` 声明。闸门（`check_skill_docs`）与控制台 `has_test` 列共用这一份——两处各写一份会出现「闸门说有覆盖、页面说没有」这种相反结论 |
| `check_skill_docs.py` | 内容纪律自检（日期 / 叙事）+ 五项跨文件结构检查（README 清单、用例命名、交叉引用、命令行选项、脚本-用例覆盖声明） |
| `check_version.py` | 版本号三处一致的唯一校验：`pyproject.toml` 的 `[project].version`、`CHANGELOG.md` 首条、git 标签 `vX.Y.Z`。静态三条（版本形态、首条相等、条目不重复且新在上）随用例跑；`--tag` 追加标签存在性、可达性与版本倒挂，**只在发版时用**——CI 是浅检出（fetch-depth 1），检出里没有标签，把它塞进 CI 只会得到一条假红 |
| `baseline_check.py` | 副本判定：本轮跑的是镜像内副本还是持久副本（`ok` / `behind` / `overlay` / `no-git`），非 `ok` 退出码非 0。容器重启只回退镜像层，判定得出来才修得对；`--json` 供脚本读取，`--persist-root` 换挂载点时不必改代码 |
| `skill_load.py` | 技能加载凭证：`SKILL.md` 是整个细则的唯一载体，会话压缩后它会被挤出上下文而脚本照旧能跑，等于凭记忆复刻旧命令。本脚本随机取一行**只打行号**，读过该行后用 `--quote` 回填开头十余字才写凭证；凭证 12 小时有效、文档一改即失效。`fetch_article` / `publish` / `exit_confirm` 无凭证退出 9，`--status` 只读体检；凭证/挑战文件结构损坏或时间戳非法按读不出处理不崩溃，凭证与挑战落盘原子写 |
| `skill_sync.py` | 版本自愈：技能目录装在容器可写层，容器重启会把本地 `pull` 的成果连同工作树一起退回镜像里那份浅克隆的旧提交，而旧脚本不会报错、只按旧细则跑。CLI 入口每次开工先做一次「只读检查 + 仅快进」：本地脏或领先就一个字不动，取不到远端只提示不阻塞，900 秒内不重复取网。`--check` 只报落后、`--force` 忽略时间戳 |
| `run_tests.sh` | 跑 `tests/` 下全部用例与上述自检；CI 与本地共用这一条命令 |
| `run_ci.sh` | 本地复现 CI 的四个阶段（ruff → 用例 → mypy → pytest+覆盖率），命令与 `ci.yml` 逐条对齐、由 `tests/test_run_ci.py` 挡漂移。缺开发期工具时非 0 退出而非静默少跑一道 |
| `run_audit.sh` / `audit_skill.sh` | 技能文档结构审计（`run_audit.sh` 包好环境，勿手搓后者） |
| `scan_qualified_concepts.py` / `scan_concept_duplication.py` | 存量取证：统计概念名里的切片限定、找「同一对象被切成多张卡」的实例（只读，不写云）；取数统一走 `search_memos_paged` 并按卡片 tags 精确过滤，`--full` 未取尽时退出码 2，结果 JSON 经 `cli_util.write_json` 原子落盘，`scan_concept_duplication` JSON 含 `mode/scanned/truncated_tags` |
| `scan_truncated.py` | 存量取证：找正文被「检索回包截断版」覆盖过的卡（正文中段缺一段）。候选只从检索回包取 id（按日期游标翻页，`--limit 0` 默认每标签取尽，并按卡片 tags 精确过滤），判定只看 `memo_batch_get` 的真实正文；取不回正文、达到显式 `--limit` 未取尽、同日游标无法前进或顶层标签树补全后最终条数不足 `total`、回包缺 `total` 或补全不全时都明说扫描不完整并退出码 2，不把「没读到」报成干净；`--json` 原子写入，失败/缺失/截断分支同样落盘并含 `failed/truncated` |
| `scan_rule_lines.py` | 存量取证：找正文里还有水平分隔线（`---` / `* * *` / `___`）的卡。卡面只有标签段、概念名、要点三块，分隔线属格式违规且会让写后回读被判「不一致」；候选按标签枚举取 id（默认 `--limit 0` 按日期游标翻页取尽并按卡片 tags 精确过滤）、判定只看真实正文，标签树不全、显式 limit 未取尽或同日游标卡死都记入 `truncated/failed`、退出码 2，`--json` 始终包含这些问题字段 |
| `push_skill.sh` | 文档改动强制推送（提交 + 推送 + 远端回读核对）。`--tag <标签名>` 只推那一个标签，走同一套通道与回读——本机可用通道只有 SSH 与 HTTPS+隧道两条，手搓 `git push` 会撞同一段 TLS 中断 |
| `sync_skill.sh` | 把仓库 `SKILL.md` 同步到实际被加载的技能目录；`--check` 只比对（审计用），不一致即非 0 |
| `rss_store.py` | RSS 条目的本地存储与状态：读/未读、按 id 或链接标记已读、保留期清理。**未读满 7 天删、已读满 1 天删**（`gc()` 是唯一实现）。「读过」只认显式 `mark_read`——不推断处理痕迹，判据是「按 SOP 处理过了」。子命令 `list` / `mark-read` / `gc` / `counts` |
| `rss_batch.py` | 批次备料与收口：`prepare` 先拉取再取 N 条未读、逐条抓正文并写 manifest；`done` 按 manifest 标记已读。只备料不判断价值，抓取失败记 `fetched=false` 且退出码非 0 |
| `rss_fetch.py` | 从 `feeds.opml`（阅读器导出的订阅清单）拉取 RSS 2.0 / Atom，归一后写入 `rss_store`，末尾自动跑保留期清理。单源失败只记账继续跑（汇总后退出码 2），一个源挂了不拖垮其余源 |

### 取件与通道

| 文件 | 职责 |
|------|------|
| `git_tunnel.py` | GitHub 本地透传通道（候选 IP / 选路 / 回落） |
| `sni_fetch.py` | SNI 被阻断时的取件通道 |
| `extract_arxiv_html.py` | arXiv HTML 正文抽取（公式按 MathML 还原） |

### 回归用例

| 文件 | 职责 |
|------|------|
| `tests/test_*.py` | 全离线。**必须叫 `test_*.py`**——`run_tests.sh` 按这个 glob 收集，名字不符就不会被跑，且不报任何错。每个文件用模块级 `COVERS = ("脚本名",)` 声明自己验证了哪些脚本；**不靠文件名同名推断** |

> **覆盖关系是声明，不是命名巧合**：`serve_console.py` 的用例叫 `test_console_serve.py`、`console_cloud.py` 的主要回归在 `test_console_web.py`、`memo_util` 的口径用例在 `test_memo_util.py`——三条都不是同名。按名字猜会把有覆盖的报成没覆盖、把没覆盖的报成有覆盖，两个方向都错且都不报错。`check_skill_docs.py` 会核四件事：每个脚本都有人认领（新增脚本不写用例即红）、声明的名字真实存在、声明之外文件里确实提到该模块、每个用例都有声明（`COVERS = ()` 表示有意不针对具体脚本）。**它不冒充覆盖率工具**：断言写得够不够只能人读。

> 回归用例全部离线、不读 token（实测：移走 `.mcp.json` 后仍全过），因此 CI 不需要任何 secret；一旦有人给用例加上真实凭据依赖，流水线会直接红，而不是被 secret 掩盖。**有多少套不在这里写死**——`tests/test_*.py` 即清单，数量以 `bash scripts/run_tests.sh` 的输出为准。

---

## 项目控制台

控制台把云端 MCP 的**能力接出来**——不只列出来，而是**在页面上直接可用**。分四个视图：

| 视图 | 内容 |
|------|------|
| **云端笔记** | 搜索卡片：关键词 · 标签 · 起止日期 · 来源 · 是否含标签 · 条数；今日回顾；点开读全文（抽屉内带**相关笔记**，可勾选「不含同标签」）；多选取全文；**新建与编辑**（过闸门后写云，写完回读验收） |
| **标签** | 云端实时标签树（可按前缀 / 深度 / 条数收窄） + 标签名搜索 + **标签重命名**（二次确认） |
| **参考** | 云端四份文本：记忆文档、用户画像、笔记格式规范、标签使用规范 |
| **能力** | **工具台**：云端 `tools/list` 现取全部工具，按云端声明的参数规格当场生成表单，**读工具填参数点「执行」就地出结果**（卡片列表可点开读全文 / 标签串 / 文本 / 原始 JSON 按形态渲染）；写工具不在此直通，只给「去专属入口」的指路按钮 |

```bash
python scripts/serve_console.py            # 启动，默认 http://127.0.0.1:8787
python scripts/serve_console.py --open     # 启动后自动开浏览器
python scripts/serve_console.py --port 9000
```

> 服务在启动那一刻加载脚本模块，**改了脚本要重启进程才生效**。端口已被占用时启动会
> 直接报错退出：两个实例同时监听同一端口会让页面内容时新时旧，极难排查。

页面按需拉 `/api/*`：

| 接口 | 内容 |
|------|------|
| `/api/cloud/memos` | 卡片列表：`keywords` / `tag` / `start_date` / `end_date` / `source` / `has_tag` / `original_only` / `limit`（无参即最近；`has_tag` 与 `original_only` 为三态） |
| `/api/cloud/memo` | 按 `id` 取单卡全文（列表里的正文可能被云端截断） |
| `/api/cloud/memos/batch` | 按 `ids` 批量取全文（逗号分隔，单次上限 10 条） |
| `/api/cloud/review` | 今日回顾 |
| `/api/cloud/related` | 相关笔记：`id`、`limit`、`no_same_tag` |
| `/api/cloud/tagtree` | 云端实时标签树：`prefix` / `depth` / `limit` |
| `/api/cloud/tags` | 按关键词搜标签名 |
| `/api/cloud/reference` | 记忆文档 / 用户画像 / 格式规范 / 标签规范四份文本 |
| `/api/cloud/tools` | 云端工具清单 + 接入状态 + 参数规格（供界面生成表单） |
| `/api/overview` | 统计字段与云端可用性 |

写与「带参数执行」走 `POST`：

| 接口 | 内容 |
|------|------|
| `POST /api/cloud/tool` | **通用只读执行**：`{name, arguments}` → 跑任一读工具并回结果（形态已归类）。写工具在此被显式拒绝 |
| `POST /api/cloud/validate` | 格式自检（委托 `validate_memo`），只报不改 |
| `POST /api/cloud/gate` | 现跑流程闸门 `sop_gate.py` 出凭证 |
| `POST /api/cloud/memo/create` | 新建卡片：两道闸门 → 写云 → 回读验收 |
| `POST /api/cloud/memo/update` | 更新卡片：先回读原文 → 两道闸门 → 写云 → 回读验收 |
| `POST /api/cloud/tag/rename` | 批量重命名标签（`max_memos` 显式声明规模）。**HTTP 200 只表示请求被处理**：写没写成看响应里的 `ok` 与 `status`（`done` / `partial` / `needs_scale` / `no_match` / `unknown`），只有 `done` 是匹配到的都改完了 |

`POST` 上只有两类用途：**改动云端的写接口**，与 **`/api/cloud/tool` 这个带参数跑读工具的入口**。
没有「执行命令」「跑脚本」的位置。

`tag` 参数须给**完整标签路径**（如 `AI/RAG`）：云端不接受裸顶层名（传 `AI` 查不到）。
`memo_search` 单次返回受云端上限约束（上限值由接口给出），到顶时界面会提示改用关键词、
标签或日期继续筛。日期须为 `YYYY-MM-DD` 且真实存在——云端对不合法日期不报错，
只返回 0 条，界面因此在本地先拦一道，避免这种静默空结果。

云端访问全部收敛在 `console_cloud.py`，三条边界：

- **两套白名单**：读只放行 `READONLY_TOOLS`、写只放行 `WRITE_TOOLS`，两个集合**分别恰等于**
  各方法实际调用的工具（回归用例按源码扫描 + `write=True` 标记锁定，不留无人使用的权限空位）；
  读路径上写工具一律拒（不带 `write=True` 放不出写请求），白名单外的任何工具名一并拒；
- **不落盘**（H26）：卡片正文只在进程内存与 HTTP 响应之间传递，不写缓存、不写访问日志；
  唯一例外是流程闸门要求的当轮草稿（`memo_body*.txt`），由收尾清理按近轮窗口回收；
- **token 不出进程**：凭证只在建连时使用，响应里只有「可用 / 不可用」这一事实。

**写不是直通**：写卡须走格式闸门与流程闸门（见 `SKILL.md`），控制台把这两道闸门做成
**可操作的步骤**而不是绕开它——`POST /api/cloud/validate` 报待修项，`POST /api/cloud/gate`
现跑 `sop_gate.py` 出凭证，写入后一律按 id **回读全文验收**（H1 / H2 / H11），更新前还要
先回读原文（H22）。任一闸门不过即 ERR 阻断，**一个字节都不会发到云端**。回读取不到全文时
既不报成功也不报失败，标成「已下发、未验收」并说明「不要重发」——报失败会引来重发，
而重发就是多一张重复卡。写工具因此不走
能力页的通用执行入口，只在「云端笔记」（新建 / 编辑）与「标签」（重命名）两个过闸门的
专属入口发生。

标签树**只在云端、本地不留快照**：控制台不缓存标签树，每次现采云端，
避免「界面显示的标签与云端实际不一致」这类漂移。

---

## 卡片格式（骨架示意）

```markdown
#标签/二级
概念名称

直接写结论句，不带任何模板前缀。

要点：
- 要点一（依据）
- 要点二
```

结构只有三层：首行标签段 → 第二行概念名 → 空一行 → 正文。**判据不在本文件复述，一律查 `SKILL.md` 编号**：
格式骨架 H14、无来源无状态 H15、无载体信息 H16、标签严格两级 H17/H18、
图片与截图只提炼内容 H19、题库与试卷只作取材通道 H35、
概念名须为名词短语（不含切片、不含谓语）H6b/H6d、材料不是概念时如何提取 H6c。
写前自检 `scripts/validate_memo.py` 会把这些判据逐条机械拦截，EXIT=0 才许写云。

> 本节历史上复写过一份规则摘要，已与 SKILL 分叉（缺 H6b/H6c/H6d 的概念名判据，
> 按旧摘要写卡会产出不合规签名，而签名是幂等查重与闸门凭证的共同依据）。
> 因此这里只留骨架示意，判据回到唯一源。

---

## 脚本工具

**写卡不要照下面这些底层命令手拼**：闸门、质检、写云、复核由 `publish.py` 一条链串起来，
手拼会绕过写前确认与「只发一次」的约束（见 `SKILL.md` 写云前闸门）。本段列的是底层通道与
单点检查的用法，供排查与特殊场景使用。

### flomo_client.py

```bash
# 列出标签树（须拿全量）
python scripts/flomo_client.py tag_tree --file tag_tree_args.json   # {"limit":2000}

# 搜索 memo（参数为 JSON，形如 {"keywords":"...","limit":10}）
python scripts/flomo_client.py memo_search --file search.json

# 新建 memo（参数 {"content":"...","format":"markdown"}）
python scripts/flomo_client.py memo_create --file create.json

# 更新 memo（覆盖式，参数 {"id":"...","content":"..."}）
python scripts/flomo_client.py memo_update --file update.json

# 读全文（参数 {"ids":["..."]}）
python scripts/flomo_client.py memo_batch_get --file read.json
```

> 参数一律以 JSON 传入（`--file <路径>` 或内联 JSON 字符串），避免中文引号被转全角。

### sop_gate.py（流程闸门）

```bash
# 术语卡：须先备好 verify.json（第 2 步网络搜索留痕）
python scripts/sop_gate.py --memo memo_body.txt --verify verify.json
# 更新场景可加 --anchor-id <本卡 id> 作推荐锚点
# 确认非术语卡：用 --skip-web 替代 --verify（凭证中留痕 web_skipped）
```

闸门会核对首行标签是否真的存在于云端标签树、代跑查重两路与复盘三路，全过后在 `.sop_gate/` 落一份带**正文指纹**的凭证。标签只差空白/全半角/大小写即视为写错（那会让同一簇分裂成两个），直接阻塞；确属新建二级的只提示不阻塞。退出码非 0 即未过，禁写云。

### validate_memo.py

```bash
# 从文件读取并自检
python scripts/validate_memo.py memo_body.txt

# 从命令行参数读取 / 从 JSON 读取 content
python scripts/validate_memo.py --content "#标签/细分\n\n概念名\n\n正文..."
python scripts/validate_memo.py --create create.json

# 特殊场景降级（闸门问题转 WARN，常规写卡禁用）
python scripts/validate_memo.py --no-gate memo_body.txt
```

**自检通过标准**：EXIT=0（0 ERR）。闸门凭证缺失 / 签名不符 / 正文指纹不符 / 已过期 / 验证未执行 / 标签核对缺失，任一情形判 ERR 阻断写云。

---

## 订阅源取件（RSS）

除了人贴链接，也可以让脚本按订阅清单拉条目。**它只负责「把条目拿到手、摆进库里」**，挑哪条、做不做卡仍走既有流程——工具不判断价值。

```bash
# 1. 拉取（读 feeds.opml，写 .rss/feeds.db，末尾自动清理过期条目）
python3 scripts/rss_fetch.py

# 只想在拉得很少时空跑：超过 6 小时才真去抓（本环境无 cron，靠调用方触发）
python3 scripts/rss_fetch.py --if-older-than 6

# 2. 看今天有什么未读
python3 scripts/rss_store.py list --unread

# 3. 对某条走完 SOP（建卡或退出留痕）后，标记已读
python3 scripts/rss_store.py mark-read "https://example.com/article"
```

**保留期**（`rss_store.py gc`，`rss_fetch.py` 每次拉取末尾自动执行）：

| 状态 | 判据 | 保留 |
|------|------|------|
| 未读 | `read_at IS NULL` | 入库满 7 天删除 |
| 已读 | 标记过 `mark-read` | 标记满 1 天删除 |

### 批次处理

素材多的时候不要一条条人肉挑，用批次机制把机械部分串起来：

```bash
# 备料：先拉取 → 取 10 条未读 → 逐条抓正文落 _tmp/ → 写 manifest
python3 scripts/rss_batch.py prepare

# 按 manifest 逐条走 SOP（哪条建卡、哪条退出留痕由你判，脚本不判断价值）

# 收口：把处理过的标记已读（all = 整批，或给编号/链接挑）
python3 scripts/rss_batch.py done all
python3 scripts/rss_batch.py done 3 7
```

manifest 落在 `_tmp/rss_batch.json`，每条带标题、链接、本地正文路径与抓取是否成功。**抓取失败的条目 `fetched=false` 且 prepare 退出码非 0**——那种条目判不了，不要标记已读，下次会重新进批。

**批次大小默认自适应**：不给 `--size` 时按「本次拉取新增了几条」定，拉多少处理多少，上限 `--max-size`（默认 100）。隔多久拉一次、每轮进多少新货本就不固定，写死个数要么剩一堆不处理、要么为凑数去翻旧未读。要处理积压的旧未读才显式给 `--size`。

`--feed` 只取某个源，`--no-fetch` 跳过拉取（仅调试用）。

**没有自动拉取**：本环境的 cron 未运行（proot 下无 init 拉起），项目内不含任何定时设施，拉取靠调用方触发。`rss_fetch.py` 会在每次运行时报告距上次拉取多久，超过 7 天（未读保留期）会提示「未读条目可能正在过期」；`--if-older-than N` 可让它在不足 N 小时时直接跳过，便于被高频调用而不重复劳动。

「读过」= **按 SOP 对这个处理过了**（建卡或退出留痕），由人显式标记。工具不推断处理痕迹——「看过标题」不是「处理完」，自动推断会让保留期失效。已读条目删掉的只是本地索引，正文与结论早已在云端。

`feeds.opml` 用阅读器导出的标准格式（`outline` 的 `xmlUrl`），一份清单两处可用；它和 `.rss/` 都不入库。

## 工作流示例

```mermaid
graph LR
    A[用户发链接] --> B(fetch_article 取正文)
    B --> C{抓取成功?}
    C -->|否| D[补 curl / 换来源]
    C -->|是| E[search 验证术语]
    E --> F[tagcheck 现采标签树]
    F --> G[dedup 两路查重]
    G --> H{命中?}
    H -->|同事件| I[publish.py --update-id 合并]
    H -->|无重复| J[按格式写作]
    J --> K[publish.py：闸门 → 质检]
    K --> M{均 EXIT=0?}
    M -->|否| N[修正后重试]
    M -->|是| O[写云（只发一次）]
    O --> P[verify_card 复核 + dedup --id 复盘]
```

---

## 安全须知

- `.mcp.json` 含个人 Bearer token，已加入 `.gitignore`，**不会入库**
- 云端无删除 API（`memo_delete` 不存在），删除卡片只能在 flomo App 手动完成
- 清空卡片 = `memo_update(content=' ')`，属常规写云动作、免确认执行；会连带置空该卡标签，只挂在它上面的独占标签会从标签树消失——引用标签簇名前须现采 `tag_tree`

---

## License

MITNC-1.1 — 见 [LICENSE](LICENSE) 文件。

此前徽章曾指向一个不存在的文件（属错误陈述），现 `LICENSE` 已补齐，徽章与文件一致。
