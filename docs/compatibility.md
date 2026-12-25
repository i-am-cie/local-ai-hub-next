# 兼容性说明（系统 / 显卡 / Python / 路径）

本文档说明 Local AI Hub 在不同系统、显卡、Python 运行时与安装路径下的支持情况、降级行为与常见问题排查。兼容性结论由 `src/local_ai_hub/compat_notes.py` 生成，总览页、环境引导页与「模式与开关」页共用同一套判定。

## 1. 结论分级

| 级别 | 含义 | 页面徽标 |
| --- | --- | --- |
| `supported` | 检测到可用的 CUDA GPU，按 GPU 路线规划 | 绿色徽标 |
| `degraded` | 未检测到可用 CUDA，或 NVIDIA 驱动不可用；按 CPU 降级路线规划 | 琥珀色徽标 |

结论输入包含：硬件快照（加速器、显卡厂商、显存、驱动状态）、Python 探测结果、环境信息（数据目录、是否具备管理员权限）。缺字段时页面优雅省略，不会报错。

## 2. 系统兼容矩阵

| 环境 | 支持情况 | 行为说明 |
| --- | --- | --- |
| Windows 10 / 11（64 位） | 主要验证平台 | 全部一键部署链路可用 |
| 其他 Windows 版本 | 未专门验证 | 尽量复用现有链路，个别组件可能需要手动配置 |
| 非 Windows（macOS / Linux） | 未纳入一键部署 | 仅作信息提示，部署链路不保证可用 |
| 纯 CPU 机器 | 可降级运行 | 推荐方案偏向 CPU 可运行的小模型；大模型、视频生成、高分辨率任务会明显变慢 |
| NVIDIA 显卡（驱动正常） | CUDA 路线 | 走 cuDNN / CUDA 运行时，按显存档位推荐模型 |
| NVIDIA 显卡（驱动缺失 / 版本过低 / nvidia-smi 无读数） | 降级 CPU | 提示更新驱动；在此之前按 CPU 模式运行，速度受限 |
| AMD 显卡 | 无 ROCm 一键链路 | Windows 下按 CPU 模式保守处理；DirectML / ROCm 需另行手动配置，不保证可用 |
| Intel / 其他 GPU / 核显 | 无 CUDA 后端 | 按 CPU 模式降级运行 |
| 无管理员权限 | 可安装到用户目录 | 平台本体与模型依赖默认写入当前用户数据目录，不需要提权；个别要求系统目录的组件需右键管理员运行对应安装程序 |

## 3. Python 运行时要求

### 3.1 版本要求

- 模型虚拟环境需要 **Python 3.11 及以上**。
- 低于 3.11 的解释器会被标记为受限版本，并在页面上提示切换。
- **打包后的 `LocalAIHub.exe` 本身不是 Python 解释器**：冻结环境下 `sys.executable` 指向 EXE，探测逻辑不会把它当作 Python 环境，需要选择本机已安装的 `python.exe`。

### 3.2 探测来源（优先级）

1. 环境变量 `LAH_PYTHON`；
2. 用户在「模式与开关 → 运行时配置」手动指定的解释器（设置项 `runtime.python_exe`，兼容旧的顶层 `python_exe`）；
3. `py` 启动器（`launcher`）；
4. `PATH` 环境变量（`path`）；
5. 常见安装目录（`common-dir`）；
6. 当前运行解释器（`runtime`，非冻结环境）。

### 3.3 受限 Python 模型

部分模型对 Python 版本有额外约束（例如仅支持 Python 3.10）。目录元数据中 `deploy.python.compat_status == "restricted"` 的模型会在运行时配置卡片上汇总提示；部署时会自动挑选符合版本要求的解释器，版本不满足时按提示切换 Python。目录缺少该字段时按普通模型处理，不报错。

### 3.4 切换解释器与缓存

- 设置项：`workbench` / `runtime` 配置段中的 `runtime.python_exe`（字符串，允许中文与空格路径，长度上限 1024 字符）。
- 切换后会自动清空两处探测缓存：`envpython` 的候选缓存与 `config` 的系统 Python 缓存，避免继续命中旧解释器。
- 旧版 `settings.json` 缺少 `runtime` 段时，加载时自动补默认值 `{"python_exe": ""}`，保持向后兼容。

## 4. 中文 / 空格路径说明

- 平台对包含中文字符或空格的数据目录、安装路径做了兼容处理，允许保留原样。
- 个别第三方依赖在这类路径上仍可能异常；如遇安装或启动失败，可尝试改用纯英文、不含空格的目录（迁移数据目录后重新探测）。
- 手动指定的解释器路径同样允许中文与空格，保存时只去除首尾空白。

## 5. 降级行为摘要

| 场景 | 降级后行为 | 建议下一步 |
| --- | --- | --- |
| 无 CUDA GPU | 规划 CPU 小模型方案 | 先试用文本小模型 / 轻量图像模型；有 NVIDIA 显卡时装好驱动后重新检测 |
| NVIDIA 驱动不可用 | 暂走 CPU，不加载 CUDA 运行时 | 安装 / 更新 NVIDIA 显卡驱动后重新体检 |
| AMD / Intel 显卡 | 不假设可用 GPU 后端 | 需要 GPU 加速时参考对应后端官方文档手动配置 |
| Python 缺失 | 部署前阻断，提示安装 / 指定解释器 | 安装 Python 3.11+，或在运行时配置中选择已有的 `python.exe` |
| Python 版本过低 | 标记受限，提示切换 | 安装 3.11+ 后在运行时配置中切换 |

## 6. ComfyUI 端口持久化

- 配置端口占用时，部署适配器自动顺延到下一个可用端口；回退端口会写回实时配置，并持久化到 `settings.json` 的 `workbench.comfyui_port`。
- 设置页重载、工作台状态与端点解析都以持久化后的端口为准；外部已有健康服务不会被强制占用。
- 端口取值范围 1024–65000，越界或脏值会回退默认 8188。

## 7. 故障排查

| 现象 | 排查方向 |
| --- | --- |
| 总览徽标显示「非 CUDA · 可降级运行」 | 确认显卡型号与驱动；NVIDIA 机器检查 `nvidia-smi` 是否有读数；无独显机器按 CPU 方案使用小模型 |
| 页面提示「未检测到可用的 Python 解释器」 | 安装 Python 3.11+；在「模式与开关 → 运行时配置」手动浏览选择 `python.exe`；确认没有误选 `LocalAIHub.exe` |
| 提示 Python 版本低于 3.11 | 切换到 3.11 及以上解释器；受限模型按其 `supported_pythons` 要求选择 |
| 安装 / 启动在含中文或空格的目录失败 | 迁移到纯英文、无空格目录后重新探测 |
| 无管理员权限下组件无法写入系统目录 | 以管理员身份运行对应安装程序；模型与数据目录保持在用户目录即可 |
| ComfyUI 端口冲突 | 端口会自动顺延并持久化；如需固定端口，在工作台配置中改成未被占用的端口 |
| 体检结果与预期不符 | 重新运行环境引导体检；检查环境变量 `LAH_PYTHON`、`COMFYUI_DIR` 等是否指向陈旧路径 |

## 8. 相关代码与测试

- 纯逻辑结论：`src/local_ai_hub/compat_notes.py`（`summarize_compatibility` / `restricted_python_notes`）。
- 设置项与缓存清理：`src/local_ai_hub/lifecycle/services/settings_service.py`、`src/local_ai_hub/config.py`、`src/local_ai_hub/lifecycle/deploy/envpython.py`。
- 页面接入：`desktop/pages/runtime_settings.py`、`desktop/pages/dashboard.py`、`desktop/pages/onboarding.py`。
- 服务摘要：`src/local_ai_hub/lifecycle/services/onboarding.py`（`detect()` / `report()` 附带 `compatibility` 字段）。
- 测试：`tests/lifecycle/test_compat_runtime.py`、`tests/test_compat_desktop.py`，以及既有的 `test_python_compat.py`、`test_hardware_compat.py`、`test_env_compat.py`、`test_comfyui_port_config.py`、`test_settings_validation.py`。
