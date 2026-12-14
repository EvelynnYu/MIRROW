# Windows 电源托管 MCP

Windows 10 / 11 单机使用的 Python 核心库与本地 stdio MCP 服务。可以约定允许电脑入睡的时段，由 MCP 客户端设置每日默认作息，也可以单独安排下一次睡眠或休眠，设置唤醒时间，或留给人手动唤醒。计划和历史保存在本机 SQLite。

**首次启动时托管和定期重启均关闭。** 建议先用只读工具查看能力。允许客户端调用策略与排程工具后，客户端就能启用托管并让电脑实际睡眠、休眠或按策略重启。首次试用请保存工作，按需逐次批准写操作。

## 在 Windows 上安装

准备 Python 3.11 或更高版本。在解压后的源码根目录（含 `pyproject.toml`）打开 PowerShell。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m unittest discover -s tests
(Resolve-Path .\.venv\Scripts\python.exe).Path
```

也可以下载 Release 中的 wheel，在 wheel 所在目录创建虚拟环境，将安装命令改成 `.\.venv\Scripts\python.exe -m pip install .\windows_power_mcp-0.3.0-py3-none-any.whl`。测试文件随源码提供。使用其他 Python 版本时按实际版本调整 `py` 参数。

## 配套本地设置面板（v0.3.0 新增）

安装包内已自带零额外依赖的本地网页设置面板，与 MCP 共用同一个 SQLite 数据库（仅监听本机 `127.0.0.1`，不对外暴露）：

```powershell
# 启动后自动打开 http://127.0.0.1:8765
$env:WINDOWS_POWER_MCP_DB = "C:\path\to\data\power_management.db"
.\.venv\Scripts\windows-power-mcp-ui.exe

# 或通过模块入口启动，自定义端口 / 不自动弹浏览器：
.\.venv\Scripts\python.exe -m windows_power_mcp --ui --port 8765 --no-browser
```

可以在网页里开关托管、配置托管时段与每日默认作息、手动登记/取消单次睡眠计划、查看醒来历史与本机只读电源体检（包含 `UNATTENDSLEEP` 与可唤醒设备警告）。如需同步在 MCP 后台自动执行定时入睡，请让 MCP 客户端（或常驻进程）与同一 `WINDOWS_POWER_MCP_DB` 配合运行。

## Windows 实机推荐电源配置（可选，按需在管理员 PowerShell 运行）

若希望自动唤醒后真正无感直达桌面、不被误唤醒打断或被系统悄悄睡回去，可按需运行：

```powershell
# 1. 关闭「无人参与系统睡眠超时」（默认 120s，否则定时唤醒后 2 分钟无输入会被系统强行睡回）
powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP 7bc4a2f9-d8fc-4469-b07b-33eb785aaca0 0
powercfg /setdcvalueindex SCHEME_CURRENT SUB_SLEEP 7bc4a2f9-d8fc-4469-b07b-33eb785aaca0 0

# 2. 关闭混合睡眠（纯 S3 睡眠对 SSD 零写入；注意若中途意外断电会丢失未保存桌面文档）
powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP HYBRIDSLEEP 0
powercfg /setdcvalueindex SCHEME_CURRENT SUB_SLEEP HYBRIDSLEEP 0

# 3. 唤醒后免重新输密码 / 跳过锁屏上滑动画（个人本地桌面按需开启）
powercfg /setacvalueindex SCHEME_CURRENT SUB_NONE CONSOLELOCK 0
powercfg /setactive SCHEME_CURRENT
# 注册表跳过锁屏上滑：HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization\NoLockScreen = 1 (REG_DWORD)

# 4. 禁止鼠标移动或有线网卡探测包半夜误唤醒（设备名以 powercfg /devicequery wake_armed 为准）
# powercfg /devicedisablewake "HID-compliant mouse"
# powercfg /devicedisablewake "Realtek Gaming GbE Family Controller"
```

## 连接本地 MCP 客户端

把 `command` 换成上面输出的解释器绝对路径。JSON 里可用正斜杠。把数据库路径换成自己可写的固定位置，同一数据库只启动一个托管进程。

```json
{
  "mcpServers": {
    "windows-power": {
      "command": "C:/path/to/.venv/Scripts/python.exe",
      "args": ["-m", "windows_power_mcp"],
      "env": {
        "WINDOWS_POWER_MCP_DB": "C:/path/to/data/power_management.db"
      }
    }
  }
}
```

由客户端启动服务，也可运行 `.\.venv\Scripts\windows-power-mcp.exe`，它会等待标准输入中的 MCP 消息。未设置数据库路径时，使用进程工作目录的 `data/power_management.db`。数据库会记录时间、备注和宿主提供的闹钟信息，保存在本地即可。诊断工具会把设备名称和部分登录策略状态返回给调用它的客户端。

先调用 `get_power_status` 检查 `policy.enabled`，再调用 `inspect_windows_power_readiness` 查看本机电源能力。请同时用 `powercfg /a` 和 Windows 电源选项核对睡眠状态及允许唤醒定时器的设置。系统语言、电池策略、固件、任务计划权限和硬件都会影响检测结果与实际唤醒。首次验证请另备闹钟。

## v0.2.0 · 每日默认作息

*（v0.3.0 在此基础上新增了 `windows-power-mcp-ui` / `--ui` 配套本地网页设置面板与 Windows 实机避坑指南，数据库完全兼容。）*

原有数据库可直接沿用。升级后保持原有托管状态，新增的两个时间字段默认留空。更新前请先停止旧进程，在同一虚拟环境安装新版，再用原数据库路径启动。

在 `update_power_policy` 中设置 `default_sleep_time`（每日入睡）和可选的 `default_wake_time`（每日唤醒），均使用本地时间 `HH:MM`。例如，以下参数会在每天 23:00 至次日 08:00 的托管时段内安排凌晨 01:15 入睡、07:45 唤醒。

```json
{"enabled": true, "window_start": "23:00", "window_end": "08:00", "default_sleep_time": "01:15", "default_wake_time": "07:45"}
```

- 入睡时间应落在托管时段内。唤醒可晚于时段结束，早于或等于入睡时刻的钟点按次日计算。计划仍受单次睡眠时长上限约束。
- 当前或下一时段的默认计划会自动生成。用 `get_power_status` 查看 `active_plan`，自动计划的来源为 `default_schedule`。临时提交一次计划可覆盖默认安排，修改默认时间会保留已有的临时计划。
- 想跳过这次休息，可调用 `decline_window_sleep`。下一时段仍沿用默认作息。错过默认入睡时间超过两分钟且尚未生成计划时，不会临时补排这次睡眠。
- MCP 参数留空字符串 `""` 可清除对应时间。清除唤醒时间后通常需手动唤醒，清除入睡时间会一并清除默认唤醒时间。省略字段或传入 `null` 表示保留现有设置。

## 排程如何执行

- `update_power_policy` 设置 `enabled`、托管起止时间、`sleep_mode`（`sleep` 或 `hibernate`）、空闲秒数、闹钟提前量、定期重启开关和间隔。默认窗口为本地时间 01:00 至 09:00，含起点、不含终点，支持跨午夜。关闭托管会取消待执行计划。
- `set_power_schedule` 写入一次计划，替换之前待执行的计划。必填 `sleep_at`，推荐用含日期的本地 ISO 时间，也接受 `HH:MM` 或 `now`。入睡时间必须在窗口内且至多提前 24 小时安排。`wake_at` 可超出窗口，省略时通常手动唤醒。没有设置默认入睡时间时，需自行提交一次计划。
- `cancel_power_schedule` 取消待执行计划并尝试清除唤醒任务。`decline_window_sleep` 还会标记该时段已拒绝，供接入窗口回调的宿主使用。
- `get_sleep_history` 查看计划、实际时间与推断的唤醒原因。可读取 `power://status` 和 `power://history` 两个 JSON 资源。

**保持客户端和服务常驻到入睡时刻。** MCP 进程约每 15 秒检查一次。客户端如果空闲时结束子进程，检查也会暂停，重连后仍可能执行有效期内的待办计划。需要停止时请先取消计划或关闭托管。

独立服务默认要求本会话键鼠空闲 180 秒，检测到活动会顺延，超过默认 45 分钟或离开托管时段会放弃本次计划。空闲检测无法感知所有后台工作。指定唤醒时间时，服务在入睡前才注册 Windows 一次性 `WakeToRun` 任务 `WindowsPowerMCP_WakeTimer`，注册失败就推迟。请避免多个实例共用该任务名。唤醒原因按计划与时间差推断。

定期重启需明确启用。按计划醒来且达到设定间隔时，服务会向 Windows 请求倒计时 25 秒重启，未保存的工作可能丢失。重启后需由宿主再次启动 MCP。请自行配置登录、应用自启和电源策略。

## Python 宿主接入

`PowerStore` 管理本地数据库。`PowerManagementService` 提供 `start()`、`stop()` 和 `tick()` 异步方法。宿主可传入以下回调。

- `external_alarms_provider` 返回 `ExternalAlarm` 列表。计划和睡前都会检查提醒，默认提前 5 分钟唤醒。手动唤醒计划也会检查接下来 24 小时的提醒。独立 stdio 进程没有绑定个人日历或系统闹钟。
- `busy_guard_provider(policy)` 返回 `SafetyCheckResult`，可按宿主自己的键鼠、会话和后台任务状态顺延。直接实例化 Python 服务时由宿主提供空闲检查。
- `on_enter_window`、`pre_sleep_hook`、`on_wake_event` 分别用于进入时段、入睡准备和醒来通知。可用 `FakePowerBackend` 做离线模拟，参考 `tests/test_service_and_mcp.py`。

发布范围为核心库、MCP 服务和模拟测试。个人日程、聊天、漫想、哨兵及设置面板由各宿主自行接入。许可见 [MIT](LICENSE)。
