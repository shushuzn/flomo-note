# 项目总则（flomo-note）

本文档是项目总则，只约定顶层目标与全局不可违背的约定；具体执行细则一律以 `SKILL.md` 为准（唯一细则源），两者不重复记录，本文件不复制 SKILL 细节。

## 项目是什么

flomo 极简卡片笔记技能：把网页、文章、想法整理成条条 flomo memo，直接写入用户云端 flomo 账号。卡片形态 = 一行标签段 + 简短正文，一事一卡、标签聚合。

## 顶层目标

- 把看到的好内容高效沉淀成云端 flomo 卡片，为往后的回顾与复用服务。
- 记录足够轻、足够快；格式统一、可被工具稳定读写。

## 核心约定（全局不可违背）

1. **笔记只在云端**：卡片正文只存在于 flomo 账号；本地不落盘任何笔记内容，绝不以"本地文件"代存云端卡片。
2. **本地只留工具**：本目录仅存放技能文档（`SKILL.md`）、本总则（`AGENTS.md`）、环境备忘（`ENVIRONMENT.md`）、脚本（`scripts/`）、项目控制台前端（`web/`）与 MCP 配置（`.mcp.json`）。git 只追踪技能/配置文档与工具，不含笔记内容。
3. **不随仓库提交**：任何含凭据的配置、以及各类**中间态产物**（流程闸门凭证等）一律不入库。具体清单以 `.gitignore` 为准，细则见 `SKILL.md`。
4. **写云免确认**：对云端数据的常规写操作（建卡、覆盖式更新、清空卡片、改标签）一律免确认，不展示等批。唯一例外是物理删除卡片（从云端彻底移除）须用户明确授权；flomo 无删除 API，删除只能用户在 App 内手动完成，技能侧不调用也不代做。**写操作的前置条件与流程细节以 `SKILL.md` 为准，本文件不复述。**
5. **来源实实在在**：卡片引用的 URL 必须真实、可核、经过抓取或核验；禁止生造来源。
6. **细则听 SKILL**：卡片格式、标签规则、记录流程、硬限清单等可执行细节，唯一以 `SKILL.md` 为准，本文件不掺演、不复制。SKILL.md 中硬限以编号（H1–Hn）单点定义，引用一律用编号。
7. **收口成闭环**：每轮工作结束前把该轮做完整、可交付；有跨轮事项必须明示，不静默丢弃。每轮收尾的固定输出项以 `SKILL.md` 为准，逐项必填、不得静默省略。
   **复盘建议禁区（硬限）**：建议的落点只能是 flomo 云端卡片（标签聚类、补挂、归并），**严禁提议改动 SKILL.md / AGENTS.md / ENVIRONMENT.md / 词表 / 脚本**——这些一律等用户另行指令，或以独立改动流程（commit + 真实 hash + push）单独处理。
8. **文档改动须附真实 hash**：凡称"已提交/已推送"，必须附真实 commit hash 供核对，并（推送后）以 `git ls-remote` / API 回读核实。推送通道选择与环境细节见 `ENVIRONMENT.md`。
9. **一份材料有几个概念就写几张卡**：材料里凡能独立成立的对象（技术、机制、制度、框架、被定义的社会分类）逐条建卡，不得只写主概念、把其余当背景丢掉；材料只给名字、信息不足以成卡时，先按流程联网检索补齐事实层，再决定建卡或按窄口径退出（补什么、不补什么见 `SKILL.md` H6c）。清单与逐条落点须进每轮收尾报告。

## 目录分工（职责分明）

- `AGENTS.md` —— 项目总则（本文件）
- `SKILL.md` —— 执行细则（唯一细则源）
- `ENVIRONMENT.md` —— 环境备忘（路径、代理、端口、推送通道等随环境变化的细节）
- `scripts/` —— 工具脚本（控制台三件套在内：`serve_console.py` 服务、`console_cloud.py` 云端访问、`console_data.py` 本地数据抽取）
- `tests/` —— 回归用例（`test_*.py`，与 `scripts/` 下的脚本一一对应；不进任何写卡流程）
- `web/` —— 项目控制台前端（静态资源；配 `scripts/serve_console.py` 起本地服务）
- `.mcp.json` —— flomo MCP 配置（含 Bearer token，已忽略）
- 笔记实体 —— 只在云端 flomo，本地不存在

## 开发维护约定（改脚本/文档时适用，与写卡流程无关）

改动脚本后必须先跑其配套回归用例，退出码 0 才算过。**本节面向维护者，不进入写卡执行路径**；写卡时不需要读本节。

- 改 `scripts/validate_memo.py` → 跑 `python tests/test_validate_memo.py`。
- 改 `scripts/sop_gate.py` 或闸门校验逻辑 → 跑 `python tests/test_sop_gate.py`（含 tag_tree 现采解析 / 查重 / 复盘的假 client 离线桩，这几处不必联网验证；含验证记录的**落点校验**——结论里的关键参数必须能在卡正文里找到，否则阻塞）。落点记录有硬约束：**每个分支一律经 `_landed_record` 返回、显式申报 `landed` 布尔，不得裸 dict 返回**；汇总行与凭证的条数只读这个字段，按键名猜会在新增分支时静默漏计（用例含源码扫描锁定这条结构约束）。
- 改 `scripts/cleanup.py`（扫描规则 / 保留项 / 收集与删除逻辑）→ 跑 `python tests/test_cleanup.py`（覆盖文件与目录两类残留的收集、保留项豁免、归档断言，临时沙箱内离线进行）。
- 改 `scripts/memo_util.py` → 跑 `python tests/test_memo_util.py`（它是三处共用的签名口径，改动影响面最大）。
- 改 `scripts/git_tunnel.py`（候选 IP / 选路 / 回落逻辑）→ 跑 `python tests/test_git_tunnel.py`（离线桩验证选路与回落，不联网）。
- 改 `scripts/console_data.py`（控制台本地侧数据抽取：`SKILL.md` 与 `scripts/` 的解析与统计字段）→ 跑 `python tests/test_console_data.py`（临时目录内离线验证解析口径）。它的 `has_test` **读 `covers.coverage_map`**（判据同源），不按「文件名是否等于 `test_<脚本>.py`」判——同名只是习惯，`serve_console.py` 配的是 `test_console_serve.py`，按名字判会在页面上显示「没有回归覆盖」，而闸门那边按声明判是有覆盖的。
- 改 `scripts/covers.py`（`COVERS` 声明的解析：名字、问题、行号区间；`coverage_map` 的聚合）→ 跑 `python tests/test_covers.py`。它是**判据的唯一实现**：闸门 `check_skill_docs` 与控制台 `console_data` 都调它，各写一份就会出现「同一事实两个出处、两个相反结论」，而页面那个更早被人看到。两条易踩的边界：**「没声明」与「声明为空元组」必须分开**（前者漏写要报，后者是有意）；核「文件里有没有提到该模块」之前**必须把声明那几行挖掉**，否则声明自己那几个字符串让判据恒真（恒真的检查等于没有检查）。模块名**不能叫 `coverage`**——那是 Python 生态里常见的第三方包（`pytest-cov` 依赖它），装了它的环境里 `import coverage` 会拿到别人家的模块。
- 改 `scripts/scan_qualified_concepts.py` / `scripts/scan_concept_duplication.py`（存量取证：按标签簇取卡、切片统计、归一化聚簇）→ 跑 `python tests/test_scan_qualified_concepts.py` 与 `python tests/test_scan_concept_duplication.py`（离线；前者假 client，后者纯函数）。两处共用 `memo_util.slice_qualifiers` 与 `concept_of`，**不得另写一套识别口径**——失配只表现为统计数字对不上，单侧用例看不出来。`collect_memos` 取数失败时**必须把失败簇回传给调用方并打印**：只留一行 stderr，「占比」类结论就建立在一个悄悄缩水的分母上（看着像「库里只有三成卡带切片」，实际是三簇根本没取到）。
- 改 `scripts/sni_fetch.py` 的解析层（chunked 解码 / 响应头）→ 跑 `python tests/test_sni_fetch.py`（离线，不建连）。**声明长度大于实际剩余字节时只返回已得部分**，不补齐、不装作完整——按声明长度切片会静默取半截数据并照样报成功，落盘一个看起来正常的短文件。
- 改 `scripts/console_cloud.py`（控制台云端访问：读 / 写两套白名单、全部已接能力、通用只读执行、字段精简、写路径的两道闸门与回读验收）→ 跑 `python tests/test_console_cloud.py`（全桩离线，不联网、不读 token；覆盖检索条件、批量与相关、云端标签树与标签名、参考文本、能力清单与参数规格归一化、通用只读执行，以及写闸门放行/拦截、回读验收、重命名前置校验与回执判定与「返回值不含 token」）。三条硬约束：**读白名单恰等于实际调用的读工具、写白名单恰等于带 `write=True` 调用的写工具**（用例按源码扫描 + `write=True` 标记分别锁定，不能留无人使用的权限空位、也不能读写混用）；**写工具不得走通用执行入口**——写要过格式与流程闸门、写完回读验收，只能在 `create_memo` / `update_memo` / `rename_tag` 里发生；**闸门不过时一个字节都不发云端**（用例断言桩客户端零调用）。
- 改 `scripts/flomo_client.py`（通道、握手、工具调用、协议发现、写后回读验收）→ 跑 `python tests/test_flomo_client.py`（离线桩验证回读比对的五类判定：一致 / 内容不符 / 回读为空 / id 对错卡 / 被截断，以及写命令内确实调用了回读）；再跑一次真实只读调用实测（`python scripts/flomo_client.py <tool>` 或起服务点一遍）。两条硬约束：**写后必须回读全文逐字比对**（只宽容空白差异；不一致即非 0 退出——凭 id 宣布成功等于把验收交给运气）；它是 H3 的唯一入口，写侧的幂等查重与成功判定不得削弱。**异常契约不许退回去**：凭据缺失 / 握手失败 / HTTP 错误 / JSON-RPC 协议错误一律抛 `FlomoError`（`RuntimeError` 子类）；**绝不用 `SystemExit` 表达调用失败**——它继承自 `BaseException`，调用方的 `except Exception` 接不住，穿透到 HTTP 服务就是连接被掐断、客户端拿到空响应（`test_console_cloud.py` 已锁住「客户端抛 SystemExit 也必须被边界转成 CloudError」）。CLI 需要退出码：`main` 内部对**可预见的失败点**（建连、取正文）自己收成返回码并带上这句的上下文，`__main__` 一律走 `cli_util.cli_entry(main, errors=(FlomoError,))`——只兜没预见到的 `FlomoError`，不让它变成 traceback。**参数解析不在这里**（已下沉到 `cli_util.py`，见下一条）：本模块不再定义 `Opt` / `parse_options`，也不该被别处为了拿它们而 import。**`FLOMO_MCP_TOOLS` 是服务端 `tools/list` 的抄本、不是事实源**：服务端加参数或去工具时它不会自己变，而服务端全表 `additionalProperties: false`，照旧抄本传参会被拒。改完抄本跑 `python scripts/mcp_contract.py`（联网，故不进离线回归）逐项核工具集合、参数名、必填项。
- 改 `scripts/cli_util.py`（命令行契约：`Opt` / `parse_options` 的缺值·重复·未知三态、`int_arg` / `float_arg` 的越界、`cli_entry` 的失败出口）→ 跑 `python tests/test_flomo_client.py`（入口与解析的契约用例在其中）与 `python tests/test_layering.py`。**它是依赖图的叶子**：不 import 任何项目内模块、不出现云端符号——纯本地脚本（如 `fetch_article.py`）靠这一点才不必牵出云端通道。`cli_entry` 的 `errors=` **必填**：云端脚本传 `(FlomoError,)`、纯本地脚本传 `()`；不给默认值、也不让本模块 import 云端模块，耦合才不会被默认值悄悄长回来（漏写是调用处的 TypeError，当场就炸，不会退化成运行时 traceback）。**`UsageError` 不继承 `FlomoError`**：继承会让 `except FlomoError` 把「打错参数」读成云端失败，与它自己的出口设计相反。**命令行数字参数不许裸 `int()`**：一律走 `int_arg` / `float_arg`——裸 `int()` 会让「打错一个字」变成一段 traceback，分不清是参数问题还是调用失败。**选项解析走声明表**（`Opt` + `parse_options`）：手写 while 循环把「选项落在末尾（漏了值）」报成「未知参数」，还对「同一选项给两次」静默取后者（`--ids A --ids B` 只读了 B）——两种错都表现为「以为核过了」。
- **分层约束**（`tests/test_layering.py`，纯 ast 扫描）：① 项目内 import 图无环；② `cli_util` 是叶子；③ import 了 `flomo_client` 就必须真用到它的**独有** API（只借 `Opt` 这类已下沉的符号＝依赖本可不存在）；④ 项目内 import 必须在文件里被用到。四条都已变异验证会红——新增脚本或挪模块边界后跑它，否则「解耦」只保持到下一次有人图省事为止。
- 改 `scripts/serve_console.py` 的接口路由或 `web/` 前端（导航项、视图、样式）→ 跑 `python tests/test_console_web.py`（离线锁定前后端对齐：导航项必须有对应视图、前端调用的接口必须存在于服务路由表、写工具名不得挂在可执行按钮上、前端不得引入外部资源、服务不得出现命令执行入口），再跑 `python tests/test_console_serve.py`（真起服务真发请求），最后起服务实测一轮；服务是多线程单例，改完须重启进程才生效（模块只在启动时加载一次）。
- **本地服务不等于只有本机能用**：任何网页都能向 `127.0.0.1` 发请求（同源策略管的是「能不能读响应」，不管「请求发不发」），而本服务有写入口。故 `do_GET` / `do_POST` 入口一律先过 `_reject_foreign()`：**Host 的宿主名须在本机名白名单内**（DNS 重绑定必须带攻击者域名，这关连读请求一起拦），**带 `Origin` 时须同站**（拦浏览器跨站写，`null` 也拒）；`Origin` 缺失按非浏览器客户端放行——强求 Origin＝本站会把全部命令行用法拒掉，这个取舍已写进函数注释，勿「顺手收紧」。白名单由 `--host` 算出，**不得出现通配或空集即放行**（空集时按回环名判）。
- `POST` 上只允许两类接口：**改动云端的写接口**与 **`/api/cloud/tool` 这个带参数跑读工具的通用执行入口**。新增任何「执行命令 / 跑脚本」型入口都属越界，`test_console_web.py` 会拦下。
- 改 `scripts/check_skill_docs.py` → 跑 `python tests/test_check_skill_docs.py`。除逐行的日期/叙事扫描外，它还有七项**跨文件结构检查**：① `scripts/` 下每个 .py 都必须在 `README.md` 出现一次；② `tests/` 下的 .py 必须以 `test_` 开头（否则 `run_tests.sh` 的 glob 收不到它，用例静默不跑）；③ 文档里引用的 H 编号 / 附录小节 / 流程步骤 / `scripts/` 与 `tests/` 下的脚本名必须真的存在；④ 文档里写的脚本命令行，选项必须是该脚本真认识的；⑤ 每个脚本都要有用例**指名认领**（见下条）；⑥ `SKILL.md` 总字数不得超过 `MAX_SKILL_CHARS`（技能文件每轮载入，规则只增不减会把要执行的那几条淹没——这条此前无人实现，文件涨到两万五千字也没报错）；⑦ 每条 H 与每个流程步骤登记在 `SKILL_ANCHORS` / `STEP_ANCHORS` 里的**操作要素记号**（脚本名、选项名、函数名、键名、硬数字）必须还在文档里，且不得写在条目自己的标题句里（写在那里永远命中，等于没查）。理由同源：入口文档漏掉一整个步骤、引用指向已被删改的名目、或参数名早在脚本里改过（写错选项只会被当成未知参数、打一行用法就退出，读者以为是环境问题），都不会让任何东西报错——引用读起来完全通顺，只是指不到东西；而「新增了一个脚本、没人测它」同样不会让任何东西报错，全量用例照样全绿，绿的只是被写到的那几条路径。七项都取**正面定义**（全部须命中），不留「历史小节可以不写」「工具类可以没有用例」这类豁免口子。
- **脚本与用例的绑定靠显式声明，不靠文件名**：每个 `tests/test_*.py` 在 import 之前写一行 `COVERS = ("脚本名",)`（不带 `.py`、不带路径），语义是「本文件**验证了**这些脚本的行为」，不是「import 了哪些」。不靠同名推断，是因为同名约定在本仓库已多处不成立（`serve_console.py` 配 `test_console_serve.py`、`console_cloud.py` 的主要回归在 `test_console_web.py`），按名字猜会把有覆盖的报成没覆盖、把没覆盖的报成有覆盖，两个方向都错且都是静默的。检查核四件事：每个脚本有人认领；声明的名字在 `scripts/` 真实存在（改名后不留悬空）；声明之外文件里确实提到该模块（防「只声明不测」，核之前会把声明那一行挖掉，否则声明自己那几个字符串会让判据恒真）；每个用例都必须有声明（`COVERS = ()` 表示有意不针对具体脚本，如跨模块约束与前后端对齐，与「漏写」严格区分）。**它拦的是「完全没声明」，不冒充覆盖率工具**——断言写得够不够，只能人读。
- **新增 / 改名 / 删除脚本时的动作清单**：写脚本 → 写配套用例并在其中写 `COVERS`（确实不可离线测的，也要在用例里对可测部分断言，别用豁免绕过）→ 在 `README.md` 表格里加一行 → 若脚本有命令行选项，文档里出现的选项必须是它真认识的 → 跑 `bash scripts/run_tests.sh`。漏任一步 `check_skill_docs.py` 都会红，不必靠记性。
- **一键跑全部离线用例：`bash scripts/run_tests.sh`**（各配套用例与内容纪律自检一并跑；改动脚本后首选，避免逐个手跑漏项）。失败用例的完整输出另存 `_tmp/tests-fail.log` 并在末尾打印路径——**不要把本脚本的输出管道给 tail 再看详情**，失败行正好在被截掉的那段，人只好重跑一遍全量去捞。
- **推送前跑 `bash scripts/run_ci.sh`**：它除了上面的用例，还跑 ruff、mypy、pytest 三道 CI 会跑而 `run_tests.sh` 不跑的检查。只跑用例就宣称「全绿」，红只会出现在推送之后——CI 连红七次而本地每次都绿，缺的就是这个本地入口。工具没装时它会直接给安装命令并退出非 0，不静默跳过。
- **事故整改走台账，不走「已整改」三个字**：被判为事故的问题（违反任一 H 条款、流程步骤或交付纪律），先 `scripts/incident.py open` 记现象与违反条款，再以真实 commit＋用例＋验证命令 `fix`，`verify` 真跑拿到退出码 0，`close` 闭环；停在 fix 或「验过未闭环」时 `push_skill.sh` 直接拒绝推送。台账落 `.workbuddy/incidents.json`，属中间态、不入库。理由：口头或卡片宣告的「已整改」没有可回读的证据，同一条会再犯一次，且没人能说出上次到底改了哪一处——这比不整改更难查。
- **评估判据改动的影响面，不在全库普查里取**：先问这条判据是阻断还是只提示——只提示就不存在「拦坏」的影响面，不必量化；确实阻断的，影响面在写入闸门处逐卡自报（卡被改到时当场报出），比一次性普查更准。全库普查要遍历标签树逐标签检索，几千次调用换来的数字改不了任何一行代码。存量取证脚本（`scan_*`）只在明确要求时跑，报出的数写成「并集下界」。
- 技能文档改动后先跑 `python scripts/check_skill_docs.py`（离线内容纪律自检，须 0 错），再跑 `scripts/run_audit.sh` 自校（已包好环境，勿手搓 `audit_skill.sh`）。
- 环境变化只改 `ENVIRONMENT.md`。
