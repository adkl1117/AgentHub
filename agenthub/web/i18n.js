/* AgentHub 控制台的中英文切换。
 * 语言存在 localStorage "agenthub.lang"（zh 默认 / en）。中文模式什么都不改；
 * 英文模式下：按词典整串精确匹配 → 正则模板 → 按「 · 」「，」切段再译，翻译文本节点和
 * placeholder / title / aria-label / 按钮 value，并用 MutationObserver 处理之后动态画出来的内容。
 * 用户/agent 产生的内容（任务、职责、摘要、标题、路径、id、模型名…）所在元素带 translate="no"（或 class="raw"），翻译器跳过。 */
(function () {
  "use strict";
  var KEY = "agenthub.lang";
  var lang = "zh";
  try { lang = localStorage.getItem(KEY) === "en" ? "en" : "zh"; } catch (e) {}
  var HAN = /[\u4e00-\u9fff]/;

  // ---------------------------------------------------------------- 词典（整串精确匹配）
  var DICT = {
    // ---- 参数扫描
    "计算方式": "Calculation mode", "单次计算": "Single run", "参数扫描": "Parameter sweep",
    "用逗号分隔同一参数的取值。留空沿用上方数值，多个参数按所有组合运行，最多 32 组。":
      "Separate values with commas. Blank fields use the input above. All combinations will run, up to 32 cases.",
    "相对误差容限": "Relative tolerance", "自动重试次数": "Automatic retries", "参数组合数": "Cases",
    "每组最多执行三次，含自动和手动重试。": "Each case can run up to three times, including automatic and manual retries.",
    "扫描结果": "Sweep results", "最近 30 次扫描": "Last 30 sweeps", "选择参数扫描": "Select a sweep",
    "每组按最后一次结果统计。查看任务可核对日志，符合条件时可重试。":
      "Only the last attempt counts for each case. Open a job to check logs and retry when eligible.",
    "组合": "Case", "误差检验": "Tolerance check", "扫描取值": "Sweep values", "位移（mm）": "Displacement (mm)",
    "参考值（mm）": "Reference (mm)", "绝对误差（mm）": "Absolute error (mm)", "相对误差": "Relative error",
    "通过组合数": "Cases passed", "查看任务": "View job", "上次任务": "Previous job", "扫描编号": "Sweep ID",
    "扫描编号不匹配，请刷新。": "Sweep ID mismatch. Please refresh.",
    "提交参数扫描": "Start sweep", "参数扫描已提交": "Sweep submitted",
    "参数组合不能超过 32 组": "A sweep is limited to 32 cases",
    "扫描值须在 1e-12 到 1e15 之间": "Sweep values must be between 1e-12 and 1e15",
    "请填写至少一个扫描参数": "Enter values for at least one sweep parameter",
    "相对误差超出数值范围": "Relative error is outside the numeric range",
    "rtol 须为 0 至 1 的相对误差限": "Relative tolerance must be between 0 and 1",
    "请指定 1 至 4 个扫描参数": "Specify one to four sweep parameters",
    "每个扫描参数需要非空数列，一批至多 32 个组合": "Each sweep parameter needs at least one value. A sweep is limited to 32 cases.",
    "只能重试最后一次失败或中断的作业，每个算例最多执行三次": "Only the latest unsuccessful attempt can be retried, up to three runs per case.",
    "扫描不存在": "Sweep not found",
    // ---- 工程计算
    "拉杆示例": "Bar example",
    "多项目管理": "Portfolio", "项目优先级": "Project priority",
    "工程计算": "Engineering", "最大并行任务数": "Max concurrent jobs", "线程总上限": "Total thread limit",
    "轴向杆计算": "Axial bar extension", "项目名称": "Project name", "执行器": "Engine",
    "长度 L（mm）": "Length L (mm)", "截面积 A（mm²）": "Area A (mm²)",
    "弹性模量 E（MPa）": "Young’s modulus E (MPa)", "拉力 F（N）": "Tensile force F (N)",
    "理论位移": "Analytical displacement", "计算位移": "Computed displacement",
    "线程数": "Threads", "超时（秒）": "Timeout (s)", "优先级": "Priority", "优先级从 1 到 9，9 最高。": "Priority ranges from 1 to 9, with 9 highest.",
    "提交计算": "Submit job", "执行环境": "Execution environment", "不可用": "Unavailable",
    "计算任务": "Calculation jobs", "选择任务查看结果与日志": "Select a job for results and logs",
    "取消任务": "Cancel job", "运行日志": "Run log", "正在取消": "Cancelling", "还没有计算任务": "No jobs yet",
    "任务编号": "Job ID", "计算参数": "Inputs", "执行次数": "Attempt",
    "创建时间": "Created", "开始时间": "Started", "结束时间": "Finished",
    "环境版本": "Environment version", "输出目录": "Output folder",
    "任务编号不匹配，请刷新。": "Job ID mismatch. Please refresh.",
    "请填写项目名称": "Enter a project name", "请选择可用的执行器": "Choose an available engine",
    "长度、截面积、弹性模量和拉力必须为正数": "Length, area, Young’s modulus and tensile force must all be positive",
    "计算任务已提交": "Job submitted", "再次点击确认取消": "Click again to confirm cancellation",
    "项目名称须为 1–80 个可打印字符": "A project name must contain 1–80 printable characters",
    "执行器未配置或不可用": "The selected engine is not configured or is unavailable",
    "只支持 length、area、young、force": "Only length, area, young and force are supported",
    "执行超时": "Execution timed out", "无效的求解结果": "Invalid solver result",
    "位移不是有效数值": "The displacement is not a valid number", "缺少有效的环境版本": "Missing or invalid environment version",
    "服务中断，未自动重跑": "The service stopped. This job was not automatically rerun.",
    "作业不存在": "Job not found", "作业已结束": "Job already finished", "队列不可用或已满": "Queue unavailable or full",
    "无法读取 engines.json": "Cannot read engines.json", "engines.json 配置项无效": "Invalid entry in engines.json",
    "引擎名称无效": "Invalid engine name", "未知引擎": "Unknown engine",
    "请在 config/engines.json 配置可执行文件的绝对路径": "Set the absolute executable path in config/engines.json",
    "请配置受信任的 .py 脚本绝对路径": "Set an absolute path to a trusted .py script",
    "需要 length, area, young, force 四个参数": "The parameters length, area, young and force are required",
    "求解目录已包含其他文件": "The solver folder already contains other files",
    // ---- 项目交接与恢复
    "项目交接": "Project handoff", "选择合作项目": "Select a project",
    "查看交接与恢复预览": "Review handoff and recovery plan",
    "重启后，请先在项目交接中核实产物，再选择恢复方式。": "After a restart, verify the artifacts in Project handoff before choosing how to recover.",
    "恢复预览": "Recovery preview", "恢复项目": "Resume project", "重新派发": "Redispatch",
    "恢复时保留已核实的交付，重派未完成项。重新派发还会重跑过期项和受影响的下游，可能产生额外用量。":
      "Resuming keeps verified deliveries and reruns unfinished work. Redispatch also reruns stale items and affected downstream nodes, which may use more tokens.",
    "保留节点": "Keep", "重派节点": "Rerun", "当前无法恢复，请核实问题后刷新预览。": "Recovery is unavailable. Check the issues and refresh the preview.",
    "确认保留已核实的交付并派发未完成项？": "Keep verified deliveries and dispatch unfinished work?",
    "确认重新派发未完成项、过期项及受影响的下游？": "Redispatch unfinished work, stale items and affected downstream nodes?",
    "确认恢复": "Confirm resume", "确认重新派发": "Confirm redispatch",
    "请刷新预览后再选择恢复方式。": "Refresh the preview before choosing a recovery action.",
    "已提交恢复请求": "Recovery requested", "追加决策或交接": "Add a decision or handoff",
    "记录类型": "Entry type", "交接说明": "Handoff note", "项目决策": "Decision", "依据（决策必填）": "Rationale (required for decisions)",
    "关联产物（可选）": "Related artifacts (optional)",
    "每行填写一个工作目录内的相对文件路径，最多 10 个，每个路径不超过 500 字，每个文件不超过 16 MiB。":
      "Enter one path relative to the working directory per line. Up to 10 files, 500 characters per path and 16 MiB per file.",
    "追加记录": "Add entry", "追加记录不会改变项目执行状态。": "Adding an entry leaves the project status unchanged.",
    "交接时间线": "Handoff timeline", "最新在前": "Newest first", "项目启动": "Project started", "节点交付": "Node delivery",
    "项目恢复": "Recovery", "项目中断": "Interruption", "交接摘要": "Handoff summary", "交付回执": "Delivery receipt",
    "有效": "Current", "缺失": "Missing", "未验证": "Unverified", "决策依据": "Rationale",
    "仓库路径": "Repository", "提交版本": "Commit", "工作区": "Workspace", "项目编号": "Project ID",
    "记录时的仓库与提交": "Repository and commit at the time",
    "还没有交接记录": "No handoff entries yet", "正在核实交接记录…": "Checking handoff entries…",
    "还没有合作项目": "No projects yet", "找不到指定项目，请重新选择。": "Project not found. Please select another project.",
    "项目编号不匹配，请刷新。": "Project ID mismatch. Please refresh.", "刷新失败": "Refresh failed",
    "请填写摘要": "Enter a summary", "请填写决策依据": "Explain the decision",
    "请检查文件数量和相对路径": "Check the number of files and their relative paths", "已追加交接记录": "Entry added",
    "未知项目": "Unknown project", "产物应为最多 10 个相对文件路径": "Enter up to 10 relative artifact paths",
    "产物路径不能为空且最多 500 字": "Artifact paths must contain 1–500 characters",
    "只有项目发起者能追加交接记录": "Only the project owner can add a handoff entry",
    "只能追加决策或交接摘要": "Only decisions and handoff notes can be added",
    "摘要不能为空且最多 1500 字": "The summary must contain 1–1,500 characters",
    "决策必须附理由，理由最多 1000 字": "Decisions require a rationale of up to 1,000 characters",
    "工作目录或仓库状态不可用": "The working directory or repository state is unavailable",
    "项目基线缺失或版本已改变": "The project baseline is missing or the version has changed",
    "仓库或工作区身份改变，请另建项目": "The repository or workspace identity has changed. Start a new project.",
    "剩余预算不足或用量不全，恢复后先暂停派发": "Budget is insufficient or usage is incomplete. Dispatch will pause on recovery.",
    "仅中断的项目可以恢复": "Only interrupted projects can be recovered",
    "只有项目发起者能恢复": "Only the project owner can recover this project",
    "交接信息已变化，请刷新后重新核对": "The handoff has changed. Refresh and check it again.",
    "当前成果或审查状态不允许此操作": "This action is unavailable for the current delivery or review status",
    "请先核对项目交接记录，再确认恢复或重派": "Check the handoff before confirming a recovery action",
    // ---- 评测与验收
    "评测与验收": "Quality & acceptance", "统计时间": "Time range", "刷新": "Refresh",
    "近 1 天": "Last 24 hours", "近 30 天": "Last 30 days", "近 90 天": "Last 90 days",
    "平台、模型与思考强度": "Platform, model and reasoning effort",
    "首次通过率只看已验收原始调用的首个决定。单次通过用量为组内总 token 除以通过数，用量不全或无通过时显示横线。各平台缓存统计口径可能不同。":
      "The first-pass rate uses the first decision on reviewed initial attempts. Tokens per acceptance divides total group tokens by accepted calls. A dash means usage is incomplete or no calls were accepted. Platforms may count cached tokens differently.",
    "验收历史": "Review history", "用量不全": "Partial usage",
    "最近调用": "Recent calls", "只看待验收": "Pending only",
    "按编号、职责或模型搜索": "Search by ID, role or model", "查找调用": "Find calls",
    "最多展示最近 100 条。展开已完成的调用可记录验收结论，退回不会自动派活。":
      "Showing up to 100 recent calls. Expand a completed call to review it. Requesting changes does not dispatch another call.",
    "已结束调用": "Finished calls", "还没有已结束的调用": "No finished calls yet", "调用完成率": "Call completion rate",
    "待验收": "Pending review", "验收通过": "Accepted", "不接受": "Rejected",
    "首次通过率": "First-pass rate", "返工次数": "Rework calls", "平均秒数": "Avg. seconds",
    "已知用量": "Known tokens", "单次通过用量": "Tokens per acceptance", "用量缺失": "Missing usage",
    "前次调用": "Previous call", "上次验收": "Last review", "验收结论": "Decision", "选择结论": "Select a decision",
    "意见（退回或不接受时必填）": "Note (required for changes or rejection)", "保存验收": "Save decision",
    "验收已保存": "Decision saved", "验收已保存，刷新失败": "Decision saved, refresh failed",
    "请填写退回或不接受的原因": "Please explain why you requested changes or rejected this call",
    "退回或拒绝必须说明原因": "Changes or rejection require a reason",
    "验收人不能为空且最多 200 字，说明最多 1000 字": "Reviewer must be 1–200 characters. Notes are limited to 1,000 characters.",
    "未知调用或调用未正常完成": "Unknown call or call did not complete successfully",
    // ---- 调度与预算
    "调度模式": "Mode", "节约": "Economy", "均衡": "Balanced", "性能优先": "Performance",
    "复杂度": "Complexity", "简单": "Simple", "中等": "Medium", "复杂": "Complex",
    "并发上限": "Max concurrent calls", "Token 预算（0 为不限）": "Token budget (0 = unlimited)",
    "允许返工续跑": "Allow session reuse for rework", "返工时新建会话": "Start a new session for rework",
    "逐节点审查": "Review each node",
    "每个节点完成后，由独立的只读 Codex 审查，推理强度提高一级，已达 xhigh 时保持同级。执行方可逐项采纳或拒绝意见并说明理由。最多审查两轮，只有审查者能放行。":
      "An independent, read-only Codex reviewer checks each completed node with reasoning effort one level higher, capped at xhigh. The worker can accept or reject each suggestion and explain why. Only the reviewer can approve a node, with a maximum of two review rounds.",
    "审查目标": "Reviews", "审查轮次": "Review round", "无有效结论": "Invalid verdict",
    "采纳意见": "Accepted", "拒绝意见": "Declined", "停止原因": "Stopped because",
    "节点未获审查者放行，后续工作已停止。请查看审查记录。":
      "The reviewer did not approve this node. Further work has stopped. See the review history.",
    "节点审查必须为布尔值": "Node review must be true or false",
    "节点审查需要可用且支持推理强度的 Codex": "Node review requires an available Codex platform with adjustable reasoning effort",
    "节点审查需要独立的 Codex 审查者，不能使用小队或嵌套审查": "Use an independent Codex reviewer for each node. Team and nested reviews are unsupported.",
    "节点未放行": "Node not approved", "独立审查": "Independent review of",
    "审查缺少唯一有效的末行结论": "The review must end with one valid verdict",
    "审查结论与回执冲突": "The review verdict conflicts with the reported outcome",
    "审查出现相互冲突的结论": "The review contains conflicting verdicts",
    "退回须提供连续编号的具体建议": "Change requests require specific, consecutively numbered suggestions",
    "仍有待回应的建议，不能同时放行": "Approval is blocked while suggestions need a response",
    "执行回应编号、决定或理由无效": "Invalid response number, decision or reason",
    "执行者没有逐条回应并说明采纳或拒绝的理由": "The worker must address every suggestion and explain each acceptance or rejection",
    "实际审查强度与计划不符": "Actual review effort differs from the planned level",
    "两轮审查结束，审查者未放行": "The reviewer did not grant approval after two rounds",
    "节点审查未放行，请另建项目处理": "Node approval was withheld. Start a new project to address the findings.",
    "节点审查只能由审查者放行": "Only the reviewer can approve a node",
    "审查调用": "Review call", "交付调用": "Delivery call", "回应调用": "Response call",
    "按已报告用量控制后续派发，运行中的调用仍可能超支。":
      "Reported usage controls future dispatches. Running calls can still exceed the budget.",
    "预览调度": "Preview schedule", "调度并发": "Concurrent calls", "Codex 默认": "Codex default",
    "不限": "Unlimited", "已用 / 预算": "Used / budget", "单次用量估计": "Estimated tokens per call",
    "范围检查": "Scope check", "受保护目录疑似越界": "Possible changes outside the allowed paths",
    "角色累计用量": "Role total", "skipped(非 git 仓库)": "Skipped (outside a Git repository)",
    "检查不完整": "Incomplete check", "授权覆盖整个目录": "Entire directory writable",
    "归属未定": "Unattributed changes", "越界改动": "Out-of-scope changes", "编码异常": "Encoding issues",
    "提高预算并继续": "Raise budget and resume", "新的总预算（token）": "New total token budget",
    "用量记录不完整，确认后提高预算以继续。": "Usage records are incomplete. Review them and raise the budget to resume.",
    "预算已用尽，后续派发已暂停。": "Budget exhausted. Further dispatches are paused.",
    "预算暂停，请先提高预算": "Paused for budget. Raise the budget first.",
    "项目未因预算暂停": "This project is not paused for budget",
    "新预算必须超过原预算和已用量": "The new budget must exceed both the current budget and usage",
    "调度策略格式错误或有未知字段": "Invalid scheduling policy or unknown field",
    "调度模式或复杂度无效": "Invalid scheduling mode or complexity",
    "并发上限必须为 1 到 5 的整数": "Concurrency must be an integer from 1 to 5",
    "预算必须为非负安全整数": "Enter a nonnegative budget within the safe integer range",
    "会话复用必须为布尔值": "Session reuse must be true or false",
    "按运行模式和任务复杂度选择并发数": "Concurrency follows the selected mode and complexity",
    "依赖关系限制并行度": "Role dependencies limit concurrency",
    "五小时或周额度使用达到 90%，降为串行": "Five-hour or weekly usage reached 90%. Running one call at a time.",
    "按可用预算和单次用量估计限制并发": "Available budget and estimated usage per call limit concurrency",
    // ---- 合作项目
    "请填写工作目录的绝对路径": "Enter an absolute path for the working directory",
    "实现与审查": "Build and review", "调研、实现、审查与总结": "Research, build, review and summarize",
    "Codex 小队": "Codex squad",
    "合作项目": "Projects", "发起合作项目": "Start a project",
    "模板": "Template", "自定义角色": "Custom roles", "工作目录（绝对路径）": "Working directory (absolute path)",
    "目标": "Goal", "编辑角色（JSON）": "Edit roles (JSON)", "发起项目": "Start project",
    "排队": "Queued", "受阻": "Blocked", "没派出": "Not dispatched", "已接受": "Accepted", "等你答复": "Awaiting your reply",
    "小队成员": "Team members", "摘要": "Summary", "平台不可用": "Platform unavailable",
    "平台不支持小队": "Platform does not support teams", "可写": "Write access", "只读": "Read-only",
    "依赖": "Depends on", "轮次": "Attempt", "等你批准写入": "Awaiting your write approval",
    "由上级 agent 答复": "The parent agent will reply", "输入答复": "Enter a reply", "发送答复": "Send reply",
    "接受现状": "Accept as is", "请填写有效的角色 JSON 数组": "Enter a valid JSON array of roles",
    "需要重启 AgentHub": "Restart AgentHub to use this feature", "请求失败": "Request failed",
    "项目已发起。需要写文件时，请到": "Project started. Approve write requests in ",
    "批准。": ".", "带意见返工": "Rework with feedback", "重跑审查": "Run review again",
    "发起者": "Started by", "控制台": "Console", "返工意见（必填）": "Rework feedback (required)",
    "再点一次取消项目": "Click again to cancel project",
    // ---- 页面标题 / 外壳
    "AgentHub 控制台": "AgentHub Console",
    "AgentHub 工作串": "AgentHub Work streams",
    "AgentHub 视图": "AgentHub view",
    "工作串": "Work streams",
    "多 agent 协作 · 只在本机": "Multi-agent collaboration · local only",
    "工作": "Work",
    "交付": "Delivery",
    "待你决定": "Needs you",
    "工单与提交": "Tickets",
    "agent 与沟通": "Agents & messages",
    "发布与推送": "Release & push",
    "演示项目": "Demo projects",
    "在新标签页打开": "Open in new tab",
    "连接中…": "Connecting…",
    "连接中断，重试中": "Disconnected, retrying…",
    "实时": "Live",
    "打开带侧边栏的界面 →": "Open the sidebar view →",
    "← 打开带侧边栏的界面": "← Open the sidebar view",

    // ---- 状态 / 阶段 / 类型 / 来源 / 步骤类型（SNAME / STAGE / KIND / SRC / STEPK / STATUS）
    "工作中": "Working", "等待中": "Waiting", "空闲": "Idle", "已完成": "Done", "失败": "Failed",
    "运行中": "Running", "已取消": "Cancelled", "等上级答复": "Awaiting parent", "重启中断": "Interrupted by restart",
    "已过期": "Expired", "超时": "Timed out", "排队中": "Queued", "已关闭": "Closed",
    "建分支": "Branch created", "已提交": "Committed", "无新改动": "No changes", "未通过": "Not passed", "通过": "Passed",
    "要修改": "Changes needed", "退回": "Sent back", "重派": "Re-dispatched", "重复": "Duplicate", "跳过": "Skipped",
    "已合并": "Merged", "已撤销": "Reverted", "批准合并": "Approve merge", "退回修改": "Request changes",
    "换人重审": "Re-review by another", "换人重试": "Retry with another", "转为改代码": "Convert to code change",
    "结案": "Close", "撤销合并": "Revert merge", "自动合并": "Auto-merge", "成功": "Success",
    "核实": "Verify", "改代码": "Code change", "完整检查": "Full check", "审查": "Review", "合并": "Merge",
    "合并后复检": "Post-merge check", "事件": "Event",
    "意见": "Feedback", "报错": "Bug report", "巡检": "Patrol", "告警": "Alert", "改代码请求": "Code change request",
    "手工": "Manual", "脚本": "Script", "agent 上报": "Agent report", "定时": "Scheduled",
    "派单": "Dispatch", "检查": "Check", "状态": "Status", "你的决定": "Your decision",
    "处理中": "Processing", "主控": "Lead",

    // ---- 决定区 / 写权限 / 授权
    "（你的决定会记进工单，然后送回队列继续）": "(your decision is recorded on the ticket, then it goes back to the queue)",
    "开启桌面提醒": "Enable desktop alerts", "桌面提醒已开启": "Desktop alerts on",
    "提醒被浏览器拒绝了": "Alerts blocked by the browser", "浏览器不支持提醒": "Browser does not support alerts",
    "写权限：": "Write access: ",
    "全局已开": "on globally",
    "（启动时设了 AGENTHUB_ALLOW_WRITE=1），子 agent 要写文件时不再逐个问你。": " (AGENTHUB_ALLOW_WRITE=1 was set at startup); you will no longer be asked each time a sub-agent writes files.",
    "逐个请求问你": "asked per request",
    "。子 agent 默认只读；主 agent 要求写文件时，请求会出现在这里，由你对这一次单独决定。": ". Sub-agents are read-only by default; when a lead agent asks to write files, the request shows up here and you decide that one case.",
    "写入授权：": "Write grants: ",
    "所有平台": "All platforms", "撤销": "Revoke",
    "手动授权：": "Manual grant: ",
    "平台（* 为全部）": "Platform (* = all)",
    "绝对路径，例如 D:\\proj": "Absolute path, e.g. D:\\proj",
    "1 小时": "1 hour", "4 小时": "4 hours", "8 小时": "8 hours", "24 小时": "24 hours",
    "新增授权": "Add grant", "已新增": "Added",
    "授权时长": "Grant duration", "授权目录": "Grant directory",
    "请求写文件：": "Write request: ",
    "想派": "wants to dispatch",
    "模型": "model",
    "上级职责": "Parent role", "工作目录": "Work dir", "写入范围": "Write scope", "任务": "Task",
    "允许写入": "Allow write", "允许写入并授权": "Allow write and grant",
    "允许并授权": "Allow & grant", "只读运行": "Run read-only", "拒绝": "Deny",
    "这一个子 agent 可以修改工作目录里的文件": "This one sub-agent may modify files in the work directory",
    "允许，并在这段时间内对该平台在所选目录下的写入自动放行": "Allow, and auto-approve this platform's writes under the chosen directory for this period",
    "照样运行，但不给写权限；它会把要改的地方写成建议交回": "Run anyway without write access; it will hand back its intended changes as suggestions",
    "不启动这个子 agent，上级会收到「已拒绝」": "Do not start this sub-agent; the parent will be told it was denied",
    "已允许写入": "Write allowed", "已允许写入并授权": "Write allowed and granted",
    "已只读运行": "Set to run read-only", "已拒绝": "Denied",
    "AgentHub：子 agent 请求写文件": "AgentHub: sub-agent requests file write access",
    "AgentHub：待你决定": "AgentHub: needs your decision",
    "意见（「退回修改」必填，其他可选）": "Note (required for “Request changes”, optional otherwise)",
    "看全过程": "View history",
    "未计 token": "tokens not counted",
    "现在没有需要你决定的事。": "Nothing needs your decision right now.",
    "最近结案：": "Recently closed: ",
    // 决定选项的提示（automation.options）
    "不再处理，清理工作目录（分支保留）": "Stop handling it and clean up the work directory (branch kept)",
    "合进本地主分支，再跑一遍检查": "Merge into the local main branch, then run checks again",
    "把你的意见交给写代码的 agent": "Pass your note to the coding agent",
    "换一个平台重新审查": "Review again on a different platform",
    "git revert 这次合并，主分支回到合并前": "git revert this merge; main goes back to how it was",
    "保留合并并结案": "Keep the merge and close",
    "你自己处理复检失败的问题": "You handle the failed re-check yourself",
    "重试": "Retry", "换个 agent 重试": "Retry with another agent",
    "同一阶段再派一次，额外放宽次数和预算；可以附一句意见": "Dispatch the same stage again with extra runs and budget; you can add a note",
    "避开上次用的平台": "Avoid the platform used last time",
    "授权这张单子改代码（只在独立分支里改）": "Allow this ticket to change code (on a separate branch only)",

    // ---- 发布与推送
    "（全部在本地；「推送到云端」要连点两次才执行）": "(all local; “Push to cloud” needs two clicks to run)",
    "项目": "Project", "本地路径": "Local path", "分支": "Branch", "上次发布": "Last release", "待发布": "Unreleased",
    "上次推送": "Last push", "不存在": "Missing", "张已合并工单": "merged tickets",
    "发布新版本": "Publish release", "推送到云端": "Push to cloud", "再点一次确认推送": "Click again to confirm push",
    "推送": "Push", "发布": "Release",
    "发布中…": "Publishing…", "推送中…": "Pushing…",
    "rules.json 里还没有配置项目。": "No projects configured in rules.json yet.",

    // ---- 自动化工单
    "自动化工单": "Automation tickets",
    "（提交 → 去重 → 规则 → 排队 → 派单 → 回执；点一行看全过程）": "(submit → dedupe → rules → queue → dispatch → receipt; click a row for the full history)",
    "类型": "Type", "（不指定）": "(none)", "标题": "Title", "描述": "Description",
    "一句话说清楚": "Say it in one sentence",
    "现象、复现步骤、期望结果": "What happens, steps to reproduce, expected result",
    "提交": "Submit",
    "创建": "Created", "来源": "Source", "原因 / 结论": "Reason / outcome", "次数": "Count",
    "派单 / 重派 / 退回修改": "Runs / retries / fix rounds",
    "还没有工单。在左边提交一个意见或报错试试。": "No tickets yet. Try submitting feedback or a bug report on the left.",
    "查看改动": "View changes",

    // ---- agent 与沟通
    "指挥关系": "Command chain", "（外圈包含内圈 = 外圈在调用内圈）": "(outer ring contains inner ring = the outer one is calling the inner one)",
    "沟通": "Messages",
    "（▼ 上级下达 · ▲ 下级汇报；正文阅后即删，只显示职责和结果摘要）": "(▼ parent assigns · ▲ child reports; message bodies are deleted after reading, only roles and result summaries are shown)",
    "全部": "All",
    "▼ 下达": "▼ Assigned", "▲ 汇报": "▲ Reported", "↔ 平级": "↔ Peer",
    "派活：": "Assigned: ", "交回结果": "Returned result", "传话": "Relayed message",
    "内容已由对方读取，平台不留存": "content read by the recipient, not stored",
    "现在没有 agent 在工作": "No agents working right now",
    "还没有沟通记录": "No messages yet",
    "各平台 token 占比，总计": "Token share by platform, total",
    "token 合计": "Total tokens",
    "子 agent 消耗 token": "Sub-agent token usage",
    "今日": "Today", "近 7 天": "Last 7 days",
    "这段时间没有可统计的调用": "No countable calls in this period",
    "在岗主 agent": "Lead agents on duty", "在岗子 agent": "Sub-agents on duty", "进行中的调用": "Calls in progress",
    "待你决定的工单": "Tickets awaiting you", "待授权写权限": "Write requests pending", "成功率": "Success rate",

    // ---- 限额
    "Claude Code 限额": "Claude Code limits", "Codex 限额": "Codex limits", "Antigravity 限额": "Antigravity limits",
    "DeepSeek 余额": "DeepSeek balance",
    "5 小时": "5 h", "每周": "Weekly",
    "已重置，等待新数据": "Reset, waiting for new data", "已用": "Used",
    "在线": "online", "离线，请打开 Antigravity 并启用“AgentHub 桥接”": "offline — open Antigravity and enable “AgentHub bridge”",
    "暂无数据": "No data yet", "查询中…": "Checking…", "余额不足，不可用": "Insufficient balance, unavailable", "可用": "Available",
    "每分钟刷新": "Refreshes every minute",
    "本机会话记录": "local session logs", "Codex 官方接口": "Codex official API", "Claude Code 状态栏": "Claude Code status line",
    "还没收到数据：打开 Claude Code 命令行窗口（桌面版不会推送）后每分钟更新；没装状态栏请先运行 scripts\\install_claude_statusline.py":
      "No data yet: open a Claude Code command-line window (the desktop app does not push) and it updates every minute; if the status line is not installed, run scripts\\install_claude_statusline.py first",
    "未设置 DEEPSEEK_API_KEY": "DEEPSEEK_API_KEY is not set",
    "服务重启中断": "Interrupted by service restart", "已开对话": "Conversation opened",
    "等待你授权写权限": "Waiting for your write approval", "上级已答复": "Parent replied",
    "你已允许写入": "You allowed writing", "你选择了只读运行": "You chose read-only",
    "自动化调度": "Auto-dispatcher", "(未知)": "(unknown)",
    "等待 Codex 限额数据": "Waiting for Codex limit data",
    "没有官方查询接口，请在 agy 里输入 /usage 查看": "No official query API; type /usage in agy to see it",
    "使用 Codex 后更新": "Updates after you use Codex",
    "打开 Claude Code 命令行窗口后每分钟更新（桌面版不会推送）": "Updates every minute after you open a Claude Code command-line window (the desktop app does not push)",

    // ---- 历史 / 成本
    "已完成的调用": "Completed calls",
    "按职责、平台、agent、模型或思考强度过滤": "Filter by role, platform, agent, model, or effort",
    "没有匹配的调用": "No matching calls",
    "模型未记录": "Model unrecorded", "思考强度": "Reasoning effort", "套餐": "Plan",
    "CLI 实际报告": "Reported by CLI", "派活时指定": "Requested at dispatch",
    "平台默认配置": "Platform default", "从本机会话记录补录": "Backfilled from local session logs",
    "agent 登记时自报": "Self-reported at registration",
    "进行中": "In progress", "职责": "Responsibility", "等审批": "Awaiting approval", "取消": "Cancel",
    "完成时间": "Finished at", "调用关系": "Call chain", "用时": "Duration", "完成了什么": "Outcome",
    "还没有已完成的调用": "No completed calls yet",
    "成本对比（近 7 天）": "Cost comparison (last 7 days)",
    "（只算已结束的调用；「无数据」= 拿不到 token 的调用数，「自报」= 子 agent 自己报的）": "(finished calls only; “No data” = calls whose tokens could not be read, “Self-reported” = reported by the sub-agent itself)",
    "平台": "Platform", "调用": "Calls", "成功 / 失败": "Success / failed", "平均": "Avg", "无数据": "No data", "自报": "Self-reported",
    "平均耗时": "Avg time", "总耗时": "Total time",
    "近 7 天还没有已结束的调用。": "No finished calls in the last 7 days.",
    "确定取消这个调用？子 agent 会被终止。": "Cancel this call? The sub-agent will be terminated.",

    // ---- 工作串页
    "概况": "Overview",
    "处理人工作量": "Handler workload", "（派单次数，含已结案）": "(dispatch counts, including closed)",
    "各阶段的工作串": "Streams by stage", "（未结案的工作串现在停在哪）": "(where open streams are right now)",
    "正在处理 / 排队中": "In progress / queued", "还没到": "Not reached",
    "↺ 退回修改的轮数　· 节点下方是这一步的处理人，×N 表示派了几次": "↺ number of fix rounds · below each node is the handler of that step, ×N = number of dispatches",
    "表格视图（同样的数据，便于复制和读屏）": "Table view (same data, easy to copy and screen-read)",
    "处理中 / 排队": "Processing / queued", "今天完成": "Done today", "今天工作串花的 token": "Tokens spent by today's streams",
    "还没有数据": "No data yet",
    "未结案": "Open", "已结案": "Closed out",
    "按标题、项目、处理人搜索": "Search title, project, handler",
    "agent 处理": "Agent work", "AgentHub 检查": "AgentHub checks", "没通过 / 失败": "Not passed / failed",
    "这个筛选下没有工作串。可以在控制台里提交一个意见或改代码请求。": "No work streams under this filter. You can submit feedback or a code change request in the console.",
    "当前阶段": "Current stage", "处理人": "Handlers", "进度": "Progress",
    "你": "You", "处理中…": "in progress",

    // ---- 远程托管模式
    "远程托管": "Autopilot", "远程托管中": "Autopilot on", "托管中": "Autopilot on",
    "托管模式": "Autopilot", "托管自动": "Autopilot",
    "开启托管": "Turn on autopilot", "结束托管": "End autopilot", "托管开启": "Autopilot started", "托管调整": "Autopilot adjusted", "托管结束": "Autopilot ended",
    "2 小时": "2 hours", "12 小时": "12 hours",
    "重新计时": "Restart timer", "从现在起重新计时": "Restart the countdown from now", "托管时长": "Autopilot duration",
    "自动通过：": "Auto-approve: ",
    "写权限请求": "Write-access requests",
    "批准合并（复检没过自动撤销）": "Approve merges (auto-revert if the post-merge check fails)",
    "失败工单自动重试一次": "Retry failed tickets once",
    "关着。不在电脑前时打开：在设定时间内，下面勾选的请求按默认选项自动通过，到期自动恢复人工审批。":
      "Off. Turn it on when you are away: for the chosen time, the requests checked below are approved with their default option, then manual approval comes back automatically.",
    "始终留给你：发布、推送、结案、退回修改、转为改代码、agent 明确要你判断的事、合并失败。":
      "Always left to you: release, push, close, send back, convert to code change, anything an agent explicitly asks you to judge, failed merges.",
    "到期，恢复人工审批": "expired, back to manual approval",
    "你手动结束了": "ended by you",
    "结束托管？之后的请求会重新等你审批。": "End autopilot? New requests will wait for your approval again.",
    "远程托管中：勾选的请求自动通过，点这里查看或结束": "Autopilot on: checked requests are approved automatically. Click to view or end it",
    "托管模式已允许写入": "Write allowed by autopilot", "托管模式自动允许写入": "Write allowed automatically by autopilot",
    "时长要是数字（小时）": "Duration must be a number of hours",
    "至少选一类要自动通过的请求": "Pick at least one kind of request to auto-approve",
    "托管模式没有开启": "Autopilot is not on",
    "合并后复检通过": "Post-merge check passed", "复检失败": "Re-check failed", "检查通过": "Check passed", "检查失败": "Check failed",
    "项目没有配置检查命令，跳过": "No check command configured for the project, skipped",
    "项目没有配置检查命令，跳过复检": "No check command configured for the project, re-check skipped",
    "没有匹配的规则，请你决定怎么处理": "No matching rule — please decide how to handle it",
    "没有可用的平台（检查 rules.json 的 tiers 和 agents.json）": "No platform available (check tiers in rules.json and agents.json)",
    "需要改代码，但工单没有指定项目": "Needs a code change, but the ticket has no project",
    "agent 认为需要你决定": "The agent thinks this needs your decision",
    "这张工单不允许改代码": "This ticket is not allowed to change code",
    "没有可用的写代码平台": "No platform available for coding",
    "agent 说完成了，但没有任何改动": "The agent said it was done, but made no changes",
    "找不到要合并的项目或分支": "Cannot find the project or branch to merge",
    "没有可撤销的合并": "No merge to revert",
    "上次发布以来没有新合并的工单": "No tickets merged since the last release",
    "找不到这张工单": "Ticket not found",
    "请写一句意见": "Please write a note",
    "这张工单没有改动": "This ticket has no changes",
    "这个请求已经处理过或已过期": "This request was already handled or has expired",
    "授权目录必须包含这次请求的工作目录和写入范围": "The grant directory must contain this request's work directory and write scope",
    "scope 要是 0、1 或 2": "scope must be 0, 1 or 2",
    "path 必须是绝对路径": "path must be an absolute path",
    "hours 必须是数字": "hours must be a number",
    "hours 要在 0 到 168 之间": "hours must be between 0 and 168",
    "授权不存在或已失效": "Grant does not exist or is no longer valid",
    "kind 和 title 必填": "kind and title are required",
    "只有发起这个调用的上级才能取消": "Only the parent that started this call can cancel it",
    "只有发起这个调用的上级才能答复": "Only the parent that started this call can reply",
    "reply 不能为空": "reply cannot be empty",
    "question 不能为空": "question cannot be empty",
    "tokens 必须是整数": "tokens must be an integer", "tokens 不能为负": "tokens cannot be negative",
    "子 agent 这一轮还没结束，几秒后再 hub_continue": "The sub-agent's current round has not finished; try hub_continue again in a few seconds",
    "你没有进行中的调用，不需要 hub_ask；可直接 hub_send 或 hub_done": "You have no call in progress, so hub_ask is not needed; use hub_send or hub_done directly",
    "控制台取消": "Cancelled from the console"
  };
  var CTX = { "step|提交": "Commit" };

  // ---------------------------------------------------------------- 正则模板（整段匹配；g = 递归翻译函数）
  function lc(s) { return s ? s.charAt(0).toLowerCase() + s.slice(1) : s; }
  var RULES = [
    [/^归档失败 (.+)$/, "Archiving failed: $1"],
    [/^求解器退出码 (-?\d+)$/, "Solver exit code $1"],
    [/^(\w+) 必须是 (\d+)–(\d+) 的整数$/, "$1 must be an integer from $2 to $3"],
    [/^(\w+) 须在 1e-12 到 1e15 之间$/, "$1 must be between 1e-12 and 1e15"],
    [/^(\w+) 必须是有限正数$/, "$1 must be finite and positive"],
    [/^产物不存在、不可读取、超限或不安全：(.+)$/, "Artifact missing, unreadable, too large or unsafe: $1"],
    [/^(.+) 未放行$/, "$1 was not approved"],
    [/^(.+) 的交付证据未通过核对 \((.+)\)$/, "Delivery evidence for $1 failed verification ($2)"],
    [/^(.+) 已用完两轮审查，请另建项目$/, "$1 has used both review rounds. Start a new project."],
    [/^节点审查无法识别执行者的推理强度 (.+)$/, "Unrecognized worker reasoning effort for node review: $1"],
    // 时间 / 数量
    [/^(\d+) 秒$/, "$1 s"],
    [/^(\d+) 分 (\d+) 秒$/, "$1 m $2 s"],
    [/^([\d.]+) 小时$/, "$1 h"],
    [/^([\d.]+) 分$/, "$1 min"],
    [/^等待 (\S+)$/, "waiting for $1"],
    [/^(\d+) 字$/, "$1 chars"],
    [/^(\d+) 次$/, "$1 runs"],
    [/^(\d+) 条$/, "$1"],
    [/^剩 (\d+) 分钟$/, "$1 min left"],
    [/^剩 (\d+) 小时 (\d+) 分$/, "$1 h $2 min left"],
    [/^到 (.+) 结束$/, "ends at $1"],
    [/^已自动处理 (\d+) 项$/, "$1 handled automatically"],
    [/^时长要在 0 到 (\d+) 小时之间$/, "Duration must be between 0 and $1 hours"],
    [/^范围只能从 (.+) 里选$/, "Scopes must be among $1"],
    [/^托管模式自动选择「(.*?)」$/, function (m, g) { return "Autopilot chose “" + g(m[1]) + "”"; }],
    [/^(\d+) 分钟内不决定就自动取消$/, "Auto-cancels in $1 min if you don't decide"],
    [/^已 (.+)$/, function (m, g) { return "for " + g(m[1]); }],
    [/^用时 (.+)$/, function (m, g) { return "Took " + g(m[1]); }],
    [/^(\d+) 分钟后重置$/, "resets in $1 min"],
    [/^(\d+) 小时 (\d+) 分后重置$/, "resets in $1 h $2 min"],
    [/^(.+) 重置$/, "resets $1"],
    [/^排队 (\d+)$/, "queued $1"],
    [/^来自 (.+)$/, function (m, g) { return "from " + g(m[1]); }],
    [/^可被调用（桥接）：(.+)$/, function (m, g) { return "Callable (bridge): " + g(m[1]); }],
    [/^官方接口 (\d+) 分钟没有更新$/, "Official API has not updated for $1 min"],
    [/^(\d+) 分钟前的数据$/, "data from $1 min ago"],
    [/^(\d+) 小时前的数据$/, "data from $1 h ago"],
    [/^最近一次查询失败（(.+)），显示的是上次成功的余额$/, "Last query failed ($1); showing the last successful balance"],
    [/^(.+) 提出$/, "asked at $1"],
    [/^派单 (\d+) 次$/, "$1 runs"],
    [/^退回 (\d+) 轮$/, "$1 fix rounds"],
    [/^(\S+) token$/, "$1 tokens"],
    [/^(.+) 的团队$/, "$1 team"],
    [/^(.+) 调用 (.+)$/, "$1 calls $2"],
    [/^进度 (\d+)%$/, "Progress $1%"],
    [/^各平台 token 占比，总计 (\d+)$/, "Token share by platform, total $1"],
    [/^(.+)：([\d,]+) token（([\d.]+)%）$/, "$1: $2 tokens ($3%)"],
    [/^(\(\d+\) )(.+)$/, function (m, g) { return m[1] + g(m[2]); }],
    [/^⚠ (.+)$/, function (m, g) { return "⚠ " + g(m[1]); }],
    [/^([!×✓]) (.+)$/, function (m, g) { return m[1] + " " + g(m[2]); }],
    [/^：(.+)$/, function (m, g) { return ": " + g(m[1]); }],
    [/^正在(.+)$/, function (m, g) { return "working on " + lc(g(m[1])); }],
    [/^排队等待(.*)$/, function (m, g) { return m[1] ? "Queued for " + lc(g(m[1])) : "Queued"; }],
    [/^处理人：(.+)（(\d+) 次）$/, "Handler: $1 ($2 runs)"],
    [/^处理人：(.+)（处理中）$/, "Handler: $1 (in progress)"],
    [/^时间：(.+)$/, "Time: $1"],
    [/^等你决定：(.*)$/, function (m, g) { return "Waiting for you: " + g(m[1]); }],
    [/^失败：(.*)$/, function (m, g) { return "Failed: " + g(m[1]); }],
    // 提示 / 结果
    [/^已提交：(.+)$/, "Submitted: $1"],
    [/^和已有工单重复，已计数（第 (\d+) 次）$/, "Duplicate of an existing ticket; counted (#$1)"],
    [/^提交失败：(.*)$/, "Submit failed: $1"],
    [/^已打 tag (\S+)$/, "Tagged $1"],
    [/^已推送：(.*)$/, function (m, g) { return "Pushed: " + (m[1] === "完成" ? "done" : m[1]); }],
    [/^发布失败：(.*)$/, function (m, g) { return "Release failed: " + g(m[1]); }],
    [/^推送失败：(.*)$/, function (m, g) { return "Push failed: " + g(m[1]); }],
    // 服务端错误
    [/^这个调用已结束（(.+)），无需取消$/, "This call has already finished ($1); nothing to cancel"],
    [/^这个调用现在是 (\S+)，不是 waiting_for_parent，不需要答复$/, "This call is now $1, not waiting_for_parent; no reply needed"],
    [/^未知 call_id (.+)$/, "Unknown call_id $1"],
    [/^未知 agent_id (.+?)(，先 hub_register)?$/, function (m) { return "Unknown agent_id " + m[1] + (m[2] ? "; call hub_register first" : ""); }],
    [/^未知 caller_id (.+?)，先 hub_register$/, "Unknown caller_id $1; call hub_register first"],
    [/^未知 from_id (.+)$/, "Unknown from_id $1"],
    [/^未知收件人 (.+)$/, "Unknown recipient $1"],
    [/^未知平台 (\S+?)(，可选 (.*))?$/, function (m) { return "Unknown platform " + m[1] + (m[3] ? "; options: " + m[3] : ""); }],
    [/^未知项目或路径不存在：(.*)$/, "Unknown project or path does not exist: $1"],
    [/^未知项目 (\S+)，可选 (.*)$/, "Unknown project $1; options: $2"],
    [/^未知处理人 (\S+)，可选 (.*)$/, "Unknown handler $1; options: $2"],
    [/^未知阶段 (.+)$/, "Unknown stage $1"],
    [/^不接受来源 (.+)$/, "Source not accepted: $1"],
    [/^来源只能是 (.+)$/, "Source must be one of $1"],
    [/^cwd 不存在：(.*)$/, "cwd does not exist: $1"],
    [/^(\S+) 是桥接平台，不支持自定义 check$/, "$1 is a bridge platform and does not support custom checks"],
    [/^(\S+) 的桥接不在线：请先打开 (\S+) 并启用 AgentHub 桥接(.*)$/, "$1 bridge is offline: open $2 and enable the AgentHub bridge first$3"],
    [/^(\S+) 不是桥接平台$/, "$1 is not a bridge platform"],
    [/^调用层数超过 (\d+)，请自己完成或交回上级$/, "Call depth exceeds $1; finish it yourself or hand it back to the parent"],
    [/^正文超过 (\d+) 字，请精简或写进文件后给路径$/, "Body exceeds $1 characters; shorten it or write it to a file and send the path"],
    [/^消息超过 (\d+) 字，请只发结论，细节写进自己的记录文件后发路径$/, "Message exceeds $1 characters; send only the conclusion and put details in your own notes file"],
    [/^事件链已有 (\d+) 层，为防止循环不再生成新工单，请在结论里写明$/, "The event chain is already $1 levels deep; no new ticket is created to avoid loops, please state it in the conclusion"],
    [/^写入范围与 (\S+)（(.*?)）冲突：(.*)，请等它结束或缩小范围$/, "Write scope conflicts with $1 ($2): $3. Wait for it to finish or narrow the scope"],
    [/^现在不能做「(.*?)」，可选：(.*)$/, function (m, g) { return "Cannot do “" + m[1] + "” now; available: " + (m[2] === "无" ? "none" : m[2]); }],
    [/^action 只能是 (.+)$/, "action must be one of $1"],
    [/^status 只能是 (.+)$/, "status must be one of $1"],
    [/^outcome 只能是 (.+)$/, "outcome must be one of $1"],
    [/^仓库当前在 (\S+) 分支，请先切回 (\S+) 再合并$/, "The repo is on branch $1; switch back to $2 before merging"],
    [/^仓库里有没提交的改动，请先提交或暂存（git stash）再合并$/, "The repo has uncommitted changes; commit or stash (git stash) before merging"],
    [/^合并冲突，已放弃这次合并：([\s\S]*)$/, "Merge conflict, merge aborted: $1"],
    [/^tag 名不合法：(.*)$/, "Invalid tag name: $1"],
    [/^推送超时（(\d+) 秒）$/, "Push timed out ($1 s)"],
    [/^无法运行 git：(.*)$/, "Cannot run git: $1"],
    [/^git (\S+) 失败$/, "git $1 failed"],
    // 工单步骤 / 原因（automation）
    [/^重复事件（来源 (.+)），只计数不派单$/, "Duplicate event (source $1); counted only, not dispatched"],
    [/^规则 (\S+)$/, "rule $1"],
    [/^第 (\d+) 次重派：(.*)$/, function (m, g) { return "Re-dispatch #" + m[1] + ": " + g(m[2]); }],
    [/^重派 (\d+) 次仍未成功：(.*)$/, function (m, g) { return "Still failing after " + m[1] + " re-dispatches: " + g(m[2]); }],
    [/^退回修改 (\d+) 轮后仍未通过：(.*)$/, function (m, g) { return "Still failing after " + m[1] + " fix rounds: " + g(m[2]); }],
    [/^退回修改（第 (\d+) 轮）：(.*)$/, function (m, g) { return "Sent back for changes (round " + m[1] + "): " + g(m[2]); }],
    [/^已经派了 (\d+) 次 agent，达到上限$/, "Already dispatched agents $1 times, limit reached"],
    [/^已用 (\d+) token，超出预算 (\d+)$/, "Used $1 tokens, over the budget of $2"],
    [/^需要改代码，但规则 (\S+) 只允许只读$/, "Needs a code change, but rule $1 is read-only"],
    [/^新建分支 (.+)$/, "New branch $1"],
    [/^没有和作者（(.*)）不同的审查平台$/, "No review platform different from the author ($1)"],
    [/^规则 (\S+) 允许自动合并$/, "rule $1 allows auto-merge"],
    [/^检查和审查都通过了，等你决定是否合并分支 (.+)$/, "Checks and review both passed; waiting for you to decide whether to merge branch $1"],
    [/^合并失败：(.*)$/, function (m, g) { return "Merge failed: " + g(m[1]); }],
    [/^撤销失败：(.*)$/, function (m, g) { return "Revert failed: " + g(m[1]); }],
    [/^已合并进本地 (\S+)：(\S+)$/, "Merged into local $1: $2"],
    [/^已合并 (\S+)，复检通过$/, "Merged $1, re-check passed"],
    [/^已合并 (\S+)$/, "Merged $1"],
    [/^合并 (\S+) 之后主分支复检没通过，要撤销这次合并吗？$/, "The main branch re-check failed after merging $1. Revert this merge?"],
    [/^已撤销合并 (\S+)，新提交 (\S+)$/, "Reverted merge $1, new commit $2"],
    [/^合并已撤销（(\S+)）$/, "Merge reverted ($1)"],
    [/^你选择了「(.*?)」(?:：(.*))?$/, function (m, g) { return "You chose “" + g(m[1]) + "”" + (m[2] ? ": " + m[2] : ""); }],
    [/^你结案了(?:：(.*))?$/, function (m) { return "Closed by you" + (m[1] ? ": " + m[1] : ""); }],
    [/^AgentHub 内部错误：(.*)$/, "AgentHub internal error: $1"]
  ];
  // 切段之后的通用规则：「键：值」「文字（补充）」
  function generic(s, g) {
    var m = /^([^：]{1,40})：([\s\S]*)$/.exec(s);
    if (m) {
      var k = g(m[1]);
      if (!HAN.test(k)) return k + ": " + g(m[2]);
    }
    m = /^([^（]*)（([^）]*)）([\s\S]*)$/.exec(s);
    if (m) {
      var a = m[1] ? g(m[1]) : "", b = g(m[2]), c = m[3] ? g(m[3]) : "";
      var r = a + (a ? " " : "") + "(" + b + ")" + c;
      if (r !== s) return r;
    }
    return null;
  }
  var INLINE = [[/(\d) 元/g, "$1 CNY"]];

  function one(s, ctx) {
    if (!HAN.test(s)) return s;
    var k = ctx ? ctx + "|" + s : null;
    if (k && Object.prototype.hasOwnProperty.call(CTX, k)) return CTX[k];
    if (Object.prototype.hasOwnProperty.call(DICT, s)) return DICT[s];
    var i, m;
    for (i = 0; i < RULES.length; i++) {
      m = RULES[i][0].exec(s);
      if (!m) continue;
      var f = RULES[i][1];
      return typeof f === "string" ? s.replace(RULES[i][0], f) : f(m, one);
    }
    var parts = s.split(/(\s*[·，、]\s*)/);
    if (parts.length > 1) {
      var changed = false;
      var joined = parts.map(function (p, j) {
        if (j % 2 === 0) { var o = one(p); if (o !== p) changed = true; return o; }
        return /[，、]/.test(p) ? ", " : p;
      }).join("");
      return changed ? joined : s;
    }
    var gen = generic(s, one);
    if (gen != null) return gen;
    for (i = 0; i < INLINE.length; i++) s = s.replace(INLINE[i][0], INLINE[i][1]);
    return s;
  }
  function tr(s, ctx) {
    if (lang !== "en" || typeof s !== "string" || !HAN.test(s)) return s;
    var m = /^(\s*)([\s\S]*?)(\s*)$/.exec(s);
    if (!m[2]) return s;
    var core = m[2];
    var out = core.indexOf("\n") >= 0 ? core.split("\n").map(function (l) { return one(l, ctx); }).join("\n") : one(core, ctx);
    return m[1] + out + m[3];
  }

  const modelSources = {
    reported: "CLI 实际报告",
    requested: "派活时指定",
    default: "平台默认配置",
    backfilled: "从本机会话记录补录",
    self_reported: "agent 登记时自报",
  };
  function modelTag({ model, effort, effort_source, model_source } = {}, esc, showMissing = false) {
    const strength = effort_source === "ignored" ? "" : effort;
    if (!model && !strength && !showMissing) return "";
    const sources = [
      model && Object.hasOwn(modelSources, model_source) ? tr("模型") + " · " + tr(modelSources[model_source]) : "",
      strength && Object.hasOwn(modelSources, effort_source) ? tr("思考强度") + " · " + tr(modelSources[effort_source]) : "",
    ].filter(Boolean);
    const label = model ? `<span translate="no">${esc(model)}</span>`
      : showMissing ? `<span class="model-missing">${esc(tr("模型未记录"))}</span>` : "";
    const detail = strength ? `${label ? " · " : ""}<span translate="no">${esc(strength)}</span>` : "";
    return `<span class="model-tag"${sources.length ? ` title="${esc(sources.join("\n"))}"` : ""}>${label}${detail}</span>`;
  }

  // ---------------------------------------------------------------- DOM 翻译
  var SKIP = '[translate="no"],.raw,script,style,noscript,pre.diff';
  var ATTRS = ["placeholder", "title", "aria-label", "value"];
  function skipped(el) { return !!(el && el.closest && el.closest(SKIP)); }
  function fixText(nd) {
    var v = nd.nodeValue;
    if (!v || !HAN.test(v)) return;
    if (skipped(nd.parentElement) || (nd.parentElement && nd.parentElement.tagName === "TEXTAREA")) return;
    var o = tr(v);
    if (o !== v) nd.nodeValue = o;
  }
  function fixAttr(el, name) {
    if (!el.hasAttribute || !el.hasAttribute(name)) return;
    if (name === "value" && !(el.tagName === "INPUT" && /^(button|submit|reset)$/i.test(el.type))) return;
    var v = el.getAttribute(name);
    if (!v || !HAN.test(v)) return;
    var o = tr(v);
    if (o !== v) el.setAttribute(name, o);
  }
  function walk(n) {
    if (n.nodeType === 3) { fixText(n); return; }
    if (n.nodeType !== 1 || n.matches(SKIP)) return;
    for (var i = 0; i < ATTRS.length; i++) fixAttr(n, ATTRS[i]);
    for (var c = n.firstChild; c; c = c.nextSibling) walk(c);
  }
  function process(n) {
    if (n.nodeType === 3) fixText(n);
    else if (n.nodeType === 1 && !skipped(n.parentElement)) walk(n);
  }

  var I18N = {
    lang: lang,
    loc: lang === "en" ? "en-US" : "zh-CN",
    t: tr,
    modelTag: modelTag,
    set: function (l) { try { localStorage.setItem(KEY, l === "en" ? "en" : "zh"); } catch (e) {} },
    toggle: function () { I18N.set(lang === "en" ? "zh" : "en"); location.reload(); }
  };
  window.I18N = I18N;

  function setupButtons() {
    document.querySelectorAll("[data-lang-btn]").forEach(function (b) {
      b.setAttribute("translate", "no");
      b.textContent = lang === "en" ? "中文" : "English";
      b.title = lang === "en" ? "切换到中文" : "Switch to English";
    });
  }
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest("[data-lang-btn]")) I18N.toggle();
  });

  function init() {
    setupButtons();
    if (lang !== "en") return;
    document.documentElement.lang = "en";
    walk(document.documentElement);
    new MutationObserver(function (muts) {
      for (var i = 0; i < muts.length; i++) {
        var m = muts[i];
        if (m.type === "childList") m.addedNodes.forEach(process);
        else if (m.type === "characterData") fixText(m.target);
        else if (m.type === "attributes" && !skipped(m.target)) fixAttr(m.target, m.attributeName);
      }
    }).observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
