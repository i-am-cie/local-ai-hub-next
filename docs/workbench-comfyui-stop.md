# 工作台 ComfyUI 显式停止与显存释放

## 目标

- 只有**本工作台自启**的 ComfyUI 实例可以被停止并释放显存。
- 外部手动启动、第三方接入或配置端口上已有的健康服务，一律视为可用 / running，**不会被停止**。
- 防止 PID 复用、陈旧记录、仅端口匹配等误杀；改端口后旧实例必须先被识别并显式停止，不静默拉起第二个重实例。

## 所有权记录

`WorkbenchService` 把自启实例的身份信息持久化到 AppPaths 数据目录下的 `comfyui_owned.json`：

| 字段 | 含义 |
| --- | --- |
| `pid` | 进程 PID（仅作为身份之一，不单独用于停止） |
| `create_time` | 进程启动时间（psutil `create_time`，防 PID 复用的主校验项） |
| `root` | ComfyUI 根目录（绝对路径） |
| `port` / `endpoint` | 实际启动端口与访问地址（以实际 owned_port 为准，不跟随当前配置端口） |
| `started_at` | 记录写入的 UTC 时间 |
| `cmdline` | 启动命令行参数 |
| `key` | 进程管理器内部句柄键 `comfyui-<port>` |

服务重建后仍可从该文件识别；记录只在身份校验通过时被信任。

## 身份校验（防 PID 复用）

停止前对存活进程做如下核对，任一不符即视为陈旧记录，**不发任何信号**，并清理记录：

1. 进程存活（psutil；无 psutil 时退化为 `os.kill(pid, 0)`，此时不做启动时间校验）。
2. `create_time` 与记录差值不超过 1.5 秒。
3. 命令行指向记录的 ComfyUI 根目录 / `main.py`。
4. 命令行 `--port` 与记录端口一致。
5. 进程管理器内句柄（若存在）必须指向同一 PID。

## 状态字段（GET `/api/workbench/comfyui`）

| 字段 | 说明 |
| --- | --- |
| `owned` | 是否为本工作台自启且身份校验通过 |
| `owned_pid` / `owned_port` / `owned_url` / `owned_root` | 自启实例身份信息（非自启时为 `None` / 空） |
| `can_stop` | 是否可被当前停止操作停止 |
| `stop_blocked_reason` | `external`（外部实例）/ `stale_record`（陈旧记录）/ `null` |
| `legacy_owned` / `owned_running_elsewhere` | 旧自启实例仍在旧端口运行 |
| `stale_record` / `stale_reason` | 记录陈旧及原因（已自动清理） |

## 端口变更处理

- 旧自启实例仍存活：`enter_comfyui` 不再静默按新端口拉起第二个实例，而是抛出提示，要求先停止旧实例。
- 旧进程已退出或身份不符：清理陈旧记录后，允许按新端口正常启动。
- 新端口被外部实例占用：沿用现有安全逻辑拒绝重复启动。

## 停止保护（拒绝杀进程）

`stop_comfyui` 在以下情况返回 `stopped=false` 且不发信号：

- 没有归属记录（外部 / 共享 / 手动启动）。
- 进程身份校验未通过（PID 复用、启动时间不符、端口 / 目录不符）。
- 存在进行中的图像生成（`_run_image` 运行计数，或库内 `status=running` 的生成记录）。
- 仍有其他共享使用方：`source=managed` 且 `runtime=comfyui` 的运行模型记录，或 `list_active_deployments()` 中 `runtime=comfyui` 的 queued/running 部署。`source=discovered` 只是外部服务的入口记录，不计为共享占用。

### 停止与生成的并发

- 图像生成计数由独立 `_gen_lock` 保护；停止判定时在同一把锁内置 `releasing` 标记并快照在跑数量，确保判定后不会有新生成进入；进行中的生成结束后计数回落。`releasing` 标记在 `try/finally` 中复位，异常不会把它卡死。
- 活动生成判定同时检查内存计数与库内 `status=running` 的生成记录（后者可跨进程 / 重启存活），命中即拒绝停止。
- `_run_image` 全程不持有停止锁，避免长时间阻塞停止操作。锁顺序为 `_comfyui_lock` → `_gen_lock`，生成侧只取 `_gen_lock`，无反向加锁，避免死锁。
- 停止优先级：进程管理器内精确句柄 `stop_key`（句柄 PID 必须与归属 PID 一致，否则不调用）→ 校验通过后的 `stop_pid`。停止成功后清理并持久化状态。操作幂等、由 `_comfyui_lock` 串行化，避免与 enter / run 竞态。

## 接口与工具

- HTTP：`POST /api/workbench/comfyui/stop`，返回 `stopped / status / detail / port / pid`。
- MCP / 工具：`stop_comfyui`，`write=True`，无必填参数；受 `mcp_write_access` 门控——禁用时由 ToolRegistry 阻断，不停止进程、状态不变。assistant 调用走同一门控。

## 桌面端

- 工作台 ComfyUI 卡片提供「停止 ComfyUI / 释放显存」按钮，仅 `can_stop` 时可用。
- 外部实例提示不会被停止；旧端口仍运行时提示可停止旧实例。
- 停止 worker 结束后重新拉取 `comfyui_status` 更新卡片，避免停后仍显示运行中；并给出 toast 反馈。

## 退出行为

- 仓库当前**不存在**退出 / 关闭时自动停止 ComfyUI 的代码。
- `AppContainer.close()` 仅关闭引擎线程池与存储库；桌面 `closeEvent` 调用它，不结束任何自启进程。
- ComfyUI 只在用户显式点击停止（或对应写接口 / 工具调用且身份校验通过）时才被停止，不会误杀用户手动启动的服务。

## 适配器侧（ComfyUIAdapter）

- `stop_model` 只停止记录明确拥有且身份匹配的**单个**实例；端口解析顺序为 `meta.owned_port` → `record.port` → 配置端口，不因配置端口改到 8199 就把旧记录 8188 解析成 8199。
- 身份校验要求绝对 `main.py` / 根目录出现在命令行，或探针工作目录（cwd）等于记录根目录；拒绝仅 `python main.py` 的异目录进程。
- 不再遍历旧端口键、不再对陈旧 PID 发信号；外部 / 共享未自启实例返回「未停止进程」。
- `start_model` 结果回带 `owned_port / owned_root / owned_create_time / owned_cmdline`；同一 owned 服务被多个模型共享时，共享判定仍由引擎层负责，适配器不同时停止多端口。

## 已知局限

- 无 psutil 时只能做存活探测，缺少启动时间校验；建议保留 psutil 依赖。
- 活动生成判断以工作台 `_run_image` 计数和库内 `status=running` 记录为准，无法识别其他进程外部发起的 ComfyUI 队列任务。
- 身份命令行校验在部分启动器下可能不包含绝对路径，此时以 `create_time` + 端口 + 存活为主。
