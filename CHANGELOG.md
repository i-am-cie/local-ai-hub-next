# Changelog

All notable changes to this project are documented here. The project follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [0.31.0] - 2026-12-31

### Added

- **简单模式本机 GGUF 首次使用闭环**：简单模式「模型下载」选中 `.gguf` 后，同页显示「运行引擎（llama.cpp）」引导：可选择已有含 `llama-server.exe` 的文件夹并检查、持久化复用（无需环境变量、不改系统 PATH）；Windows x64 下经用户明确同意，可按固定官方 `ggml-org/llama.cpp` `b13833` CPU 便携运行时（`llama-b13833-bin-win-cpu-x64.zip`，27,825,834 字节，SHA-256 `b86e7b5691e792a8ea4686eb2039edab8cb44b50ae84700313e3fd9f7242becf`）在线准备到当前数据目录隔离环境目录，或校验后导入同一官方离线包；提供来源、大小、目录说明、进度、取消、重试与固定摘要校验。已托管卡片同页支持「测试一下」与原始问题输入，只把问题发给本机刚启动的模型并显示结果；失败提供下一步与原因；启动、停止、移除登记有进度并同步计数，移除登记不删除、不改写原 GGUF。全程不接管外部已运行服务。
- **本机已有 GGUF 交给平台托管（桌面 UI / REST / MCP）**：专业模式「模型库」支持顶部「选择已有 GGUF…」及扫描卡片「用平台托管 / 移除登记」，简单模式支持选择 `.gguf`、同页运行引擎准备/选择、托管、测试、停止与移除登记。平台只读引用既有 `.gguf` 原文件（不下载、不复制、不硬链接、不改写），由本机受信 `llama-server.exe` 或经用户同意准备/校验的隔离官方 CPU 运行时启动，并按平台自有 PID、创建时间、命令行与端口归属管理；停止/重启只回收自有进程。运行时兼容「设置 → 本机扫描」中的 `llama.cpp 目录`、`LLAMA_CPP_DIR` 与受控本地配置；默认 CPU（`n_gpu_layers=0`、`ctx_size=2048`），不自动探测 GPU 层。按 UID 入口为 `POST /api/models/{uid}/manage` 与 MCP `manage_existing_gguf`（受 `mcp_write_access` 写权限门控）；外部服务、外部进程或端口占用不接管、不终止、不删除。
- **可维护的安装器卸载安全回归入口**：`tests/installer_safety/` 提供无外部路径参数、每次在系统临时目录新建唯一运行目录的隔离测试入口（拒绝复用旧目录；仅编译无安装节的 TEST-ONLY 桩，不触碰宿主真实安装、注册表或用户数据），用真实字节锁夹具与父级目录联接夹具验证共享安全逻辑。

### Fixed

- **安装器卸载数据保护与作用域隔离**：`installer/LocalAIHub.iss` 与共享安全逻辑 `installer/LocalAIHub.safety.iss` 移除卸载前的 `taskkill /F /IM LocalAIHub.exe /T` 与无条件开机启动项删除，取消卸载不再有副作用；初始化阶段只读检查本安装数据目录的实例与控制状态，运行中交互提示退出并中止，静默以退出码 5 中止，不按进程映像名杀进程，不影响其他路径或作用域的同名实例。数据目录、归属标记与开机启动项按 `IsAdminInstallMode` 区分 HKCU/HKLM；开机启动项仅在 `Run\LocalAIHub` 精确指向本次 `{app}\LocalAIHub.exe` 时清理，保留升级目录/数据与正常安装后的自检。默认保留所有用户数据；兼容保留 `/DELETEDATA=1` 并**收紧**为：仅当当前作用域注册表 token 与 `.local-ai-hub-installer-owner` 标记匹配、路径每一级父目录和目标都是普通目录（拒绝父级/子级 junction 等重解析点及无法确认的路径查询）、实例明确已退出且字节锁已释放时，才按项目实际生成位置的固定**白名单**逐文件清理已知应用状态/缓存，**不递归删除目录**，不删除 GGUF、作品、日志、运行时、用户放入的其他文件或链接目标；根 `settings.json` 等通用或位置不符的文件、混用/不明目录全部保留并提示手动检查。清理前（卸载确认后以及每个锁/白名单文件删除前）重新核对路径安全、归属、实例与锁占用；确认后实例又启动或归属变化则保留全部锁/数据，不强杀。新安装使用系统 `UuidCreate` 生成唯一 GUID 归属 token（不再按秒生成，生成失败不认领目录）；旧时间戳 token 升级继续按原 token 匹配保留。进程状态区分已退出（`OpenProcess` 错误 87 或退出码非 259）与无法确认（访问被拒/其他错误/`GetExitCodeProcess` 失败），并对锁文件做真实非阻塞字节锁探测；元数据损坏、只有锁无元数据或锁被持有均阻止清理。父级为目录联接、下一层为普通目录且含相同归属标记与样本文件的路径同样拒绝，链接及目标数据原样保留。
- **扫描根目录直属 GGUF 漏扫**：`discovery.py` 对每个生效扫描根同时收集根目录直属 `.gguf` 与子目录模型，每条完整 GGUF 独立 per-file 登记（按真实路径去重，`install_path`/`metadata.gguf_path` 指向原文件）；跳过 `mmproj`/`projector`/视觉投影器与分片，保持每根 150 条、models-- 200 条与截止时限；旧目录形态记录仍可解析托管，多个独立 GGUF 可分别选择正确文件。
- **llama.cpp 目录持久化位置兼容**：`llamacpp.py` 按显式文件 → `data_dir` → `data_dir.parent` → `core_data_dir` 依次查找并跳过坏 JSON，解决扫描/设置页写入的 `local_overrides.json` 与旧 adapter 读取位置不一致导致的误报未检测到受信 llama.cpp；重开找回可复用。
- **Blender MCP 固定本地盘探测与入口复用**：仅保留系统 `GetDriveTypeW` 判定的固定本地盘，排除可移动盘、网络盘、光驱、RAM disk 与未知盘，仍只查固定候选布局，不递归、不探端口、不执行脚本；入门引导复用 `ExternalMcpService.blender_mcp_dir()`，与外部 MCP 接入页结果一致，发现条目保持 `enabled=false` 不自动信任或启动。
- **H3/tela 出片保护与成片校验**：默认配方保持 960×544 / 107 帧 / NVFP4，不降级；渲染在目标目录独占临时目录输出，先校验 MP4 容器与视频内容（优先 ffprobe，缺失时用 ffmpeg 全解码校验编码、分辨率、帧数、时长等，拒绝空文件、伪造或严重截断），通过后才原子替换目标成片；失败、超时或校验失败保留原成片并只清理本次临时物。尊重 `TELA_SPILL_DIR`，不可用时回退到可写本地隔离目录，移除对固定机器盘符的依赖；`TelaH3Provider` 原子写 prompt，去掉成片整文件重复读写；新增通用 `validate_video_playable()`（ffprobe 优先、缺失时 ffmpeg 全解码回退）。H3 NVFP4 权重匹配新增精确下划线别名 `minimax_h3_ref2va_nvfp4.safetensors`，保留官方连字符名与既有精确兼容别名，不接受子串/前缀匹配，INT8/FP8 不误选。`FFmpegComposeProvider._concat` 改为临时目录输出并校验可解码视频与有效时长后原子替换，失败或超时保留旧片并清理临时物；concat 复用共享 `toolchain.find_ffmpeg()`（PATH + 包内回退），找不到时明确失败关闭；Compose 能力探测同步改用 `find_ffmpeg()`。
- **新机无系统 ffmpeg/ffprobe 的验片回退与正式打包媒体门禁**：`LocalAIHub.spec` 动态收集官方 `imageio-ffmpeg` 打包层数据、ffmpeg 二进制与许可（`importlib.metadata` + `find_spec`，不硬编码虚拟环境路径或版本）；开发构建缺包时保持告警。新增 fail-closed 的 `scripts/check_bundle_media.py`：`build_desktop.ps1` 构建完成后与 `build_installer.ps1` 调用 ISCC 前自动确认 onedir 存在包内 `imageio_ffmpeg/binaries/ffmpeg*.exe` 且可实际运行（`-version` 退出 0 并输出 ffmpeg）、`imageio_ffmpeg-*.dist-info/licenses/LICENSE*` 非空、`THIRD_PARTY_NOTICES.md` 含 imageio-ffmpeg/FFmpeg/BSD/GPL 许可归属信息；缺失或检查失败即非零退出并阻止正式发布。`THIRD_PARTY_NOTICES.md` 拆分包装层 BSD-2-Clause 与包内 FFmpeg 9.0.2 GPL 系二进制的归属、版本、哈希与源码获取说明，并注明上游 wheel 不含 ffprobe。
- **模型测试向导磁盘写入知情确认**：仅当所选测试配置存在写入磁盘风险（`fit.uses_disk_streaming`）时，操作区显示简短风险说明与短勾选框；未勾选时开始按钮禁用并提示，确认仅对当前选择有效，改选配置或每次开始测试后重置。后端 `OnboardingService.start_model_trials(..., disk_write_ack=...)` 与 `POST /api/onboarding/trials/start` 同步强制校验，未确认的 spill 配置直接拒绝；不写盘配置流程不变。
- **首次引导状态一致性与失败恢复**：向导中途关闭或崩溃后再次启动自动回到中断步骤，并保留已选用途、档位与模型选择；首启“已展示”标记只在用户明确跳过或完成后落库，重置时与 `onboarding.json` 一并清空，老用户不再被自动打扰。创建失败、暂无部署记录的组件在向导行内展示组件名、失败原因与修复建议，可单项重试或继续；暂停任务提供“继续”续跑，取消/失败提供“重新开始/重试”；完成页仅保留一个“完成引导”主入口，步骤为空时不再渲染空步骤条卡片。
- **简单模式首页与向导界面收尾**：主窗口最小尺寸降至 1180×720（内容区可滚动，1280×720 可用）；简单模式首页三张主操作卡在首屏单行呈现，首页只保留一条必要落盘风险提示；“我的作品”改为通栏紧凑横向入口并保留查看按钮；“开始使用/完成引导”主入口置于 Star 之前，完成页统计按真实数据展示；新增带高对比对勾的 `CheckBox` 及禁用态样式。
- **部署磁盘预检与 Ollama 存储口径**：`DeploymentEngine` 预检同时检查工作目录与 Ollama 实际模型目录（`OLLAMA_MODELS` 或默认 `~/.ollama/models`）；远程/UNC/无法读取位置不误拦，并通过部署日志记录依据与限制；Ollama adapter 与引擎统一使用该解析结果，Python/ComfyUI 仍检查工作目录所在盘。
- **远程目录缓存与显式档位策略**：启动恢复远端缓存时，同版本但 `content_digest` 不同且通过校验的缓存快照可覆盖内置事实并跨重启保留，旧版本不回滚；`load_remote_cache` 校验新版 envelope.digest，拒绝截断或手改缓存；`build_tier_plan` 对显式策略（installed_first/speed/quality/low_resource/extreme）实际改变文本候选排序，默认策略保持既有优先序。

### Changed

- **桌面依赖与文档**：README 拆分核心 CLI 与桌面 GUI 依赖说明，`docs/DESKTOP.md` 更新入口与构建说明；同步 ARCHITECTURE / LIFECYCLE_ARCHITECTURE / SUPABASE / USER_GUIDE / DRAMA 文档（DRAMA 修正 H3 checkpoint 为 `minimax-h3-ref2va-nvfp4.safetensors`、sampler `euler`、默认 seed 20261216），并规范 `scripts/build_model_profiles.py`、`scripts/expand_model_profiles.py` 与 `cli.py` 的格式/UTC 用法。

### Tests

- 新增 `tests/test_v0305_h3_tela_atomic.py`、`tests/test_drama_compose_ffmpeg.py`、`tests/test_bundle_media_check.py`、`tests/test_v0305_llama_runtime.py`、`tests/test_v0305_first_use_ui.py`、`tests/test_v0305_host_gguf_ui.py`、`tests/test_v0305_simple_home_ui.py`、`tests/test_v0305_trial_disk_consent.py`、`tests/test_main_window_chrome.py` 及 `tests/lifecycle/` 中已有 GGUF/引擎/运行时/扫描/首启相关回归；覆盖原子出片与失败保留、ffmpeg 回退与打包媒体门禁、固定运行时规格与安全解压、本机 GGUF 选择到移除、磁盘知情确认、首启恢复、部署磁盘预检与远端缓存策略。
- 扩充 `tests/test_installer_v0130.py`：安装器契约同时读取 `LocalAIHub.iss` 与 `LocalAIHub.safety.iss`，覆盖卸载安全/数据保护合约（禁止 `taskkill`/递归删除、取消初始化只读、运行中静默非零中止、作用域隔离、精确路径自启匹配、GUID 归属令牌、逐级重解析点检查、进程三态/字节锁探测、清理前重核、白名单收窄）及 `docs/DESKTOP.md`/`docs/USER_GUIDE.md`/`README.md`/`CHANGELOG.md` 文档一致性检查；`tests/installer_safety/` 提供隔离行为回归入口与真实字节锁夹具，验证共享安全逻辑（不执行真实安装/卸载）。
- 标准回归见仓库 CI 配置（含核心测试、隔离桌面 GUI 分片与覆盖率门禁）；发布前已对版本、锁、vendor、代码质量与受影响测试做核查，结果记录在发布证据中。

## [0.30.5] - 2026-12-30

### Fixed

- **模型测试向导档位资源徽标误标**：`_tier_resource_summary()` 现在只汇总该档位实际展示的文本测试配置，不再把配套模型的 `needs_offload` / `ssd_stream` 混入档位徽标。8GB+32GB 的轻松档只有 `Qwen3.5 4B`（`fit=ideal`、全量驻留），不再因配套 SDXL 需内存卸载而误标「部分配置走内存卸载（不写盘）」；专业模式显示「全量驻留显存」，简单模式不显示正向徽标。
- **单配置不再使用“部分配置”措辞**：档位资源汇总按实际配置数量与状态输出单配置/全部配置/部分配置，多配置混合状态才使用“部分配置”。16GB 内存榨干档单配置仍显示「可能写入磁盘（SSD 流式）」。
- **简单模式保持简洁，没有问题不提示**：模型测试向导在简单模式下只显示需要注意的黄色风险徽标（写入磁盘/资源吃紧/显存不足等）；隐藏「全量驻留显存」「可运行 · 无需卸载」「内存卸载 · 不写盘」等无问题状态、档位宣传语、配套模型明细、模型生成特点、完整预测拆解、社区样本与社区排行。只保留档位名、推荐标记、模型名、已安装/需下载、简短的「预计约 X tokens/s」以及真正的风险提示。专业模式保留完整档位徽标、配套模型资源标签与生成特点。
- **配套模型补全资源标签**：专业模式测试向导「配套模型」行逐项显示该配套模型的资源标签（如「图像：Stable Diffusion XL Base 1.0（内存卸载 · 不写盘）」），与档位文本配置徽标区分，避免歧义。

### Tests

- 新增 `tests/test_model_trials.py` 回归：8GB+31.4GB 轻松档徽标为「全量驻留显存」且配套 SDXL 仍需内存卸载；所有单配置档位不得出现“部分配置”；16GB 内存困难档/榨干档分别显示「内存卸载 · 不写盘」/「可能写入磁盘（SSD 流式）」；补充 `_tier_resource_summary` 多配置混合状态单测。
- 新增 `tests/test_onboarding_desktop.py` 简单模式回归：正向状态/配套/生成特点/预测拆解/社区样本全部不显示，保留模型选择信息与黄色风险提示；专业模式仍显示完整徽标、配套模型与生成特点。

## [0.30.4] - 2026-12-30

### Added

- **模型知识档案与硬件画像接入运行时**：新增 `src/local_ai_hub/data/model_profiles.json`（133 条：text 51 / image 21 / video 18 / upscale 12 / audio 14 / 3d 17）、`hardware_profiles.json` 与 `model_knowledge.py`。档案记录生成特点、擅长场景与限制、权重组/量化/运行配方、最低/推荐显存·内存·磁盘、runtime、证据来源与置信度、实测/估算标记及生命周期；`content_sha256` 与必填字段校验防止运行时与调研数据脱节。
- **可部署池与研究档案分离**：只有 `runtime_status=supported`（66 条）进入 `tiers.py`、`personalized.py`、`model_trials.py`、`lifecycle/services/onboarding.py`、`lifecycle/core/recommender.py` 的统一推荐/测试池；`research`（62 条）与 `unsupported`（5 条）只作知识档案，不能伪装成一键可部署或作为凑数候选，`retired` 不入池。
- **本地 overlay 与扩展导入接口**：支持 `model_profile_overlay.json` 原子写入、`import_model_profile_update`、`import_user_measurement`、`import_hardware_profile` 与 `evidence_overlay_for`；`benchmark_records/community_stats` 可以证据加权影响排序且保留来源/置信度。overlay 不允许把 `research` 提升为 `supported`；云端后端与大规模实测本轮未上线，schema 与加载入口已预留。
- **推荐卡与测试卡展示中文生成特点**：引导、模型测试与个性化推荐卡展示档案中的擅长场景、输出特点、速度/画质/资源特征与限制；未安装模型不显示「（本机）」。
- **v0.30.4 深色复核截图**：离屏 Qt 使用真实推荐/测试选项数据渲染 8GB+32GB 自然选优四档与档案生成特点、8GB+8GB 过滤 H3 与减少档位说明、24GB+16GB H3 6GB/镜写盘提示、AMD 非 CUDA 保守回退；截图为数据渲染复核图，非安装版人工点击实拍。

### Fixed

- **统一模型推荐：移除按单一硬件配置写死的特判**：根因是推荐分别由 `personalized.py::_band_profiles()`（按显存档硬编码模板）、`model_trials.py::_h3_nvfp4_preferred()`（CUDA+8GB+30GB 覆盖所有档位视频 H3 / 图像 Qwen）、`tiers.py::build_tier_plan()` 与 `onboarding.py::_catalog_options()`（`h3_promote` 仅 8GB+30GB）四套规则产生，导致不同入口结论分裂。现所有入口统一使用 `tiers.evaluate_model()` 的硬件 fit（显存/内存/磁盘/CUDA/空闲资源）与模型目录质量/速度/档案证据排序；旧 `_band_profiles` CUDA 写死模板不再覆盖运行时结果。
- **每配置自然选优，不硬凑四档**：同一模型不得跨档重复（全局唯一）。每档先按真实 fit、质量与可用性独立选出最合适模型；若各档自然形成不同选择就展示，最优模型与其他档位冲突或候选不足时本档留空/减少档位并说明原因，不改推次优、未验证或重复模型凑数。这不是「必须四档都不同/必须尽量不同」的硬门槛。
- **关键硬件规则**：4/6GB 过滤 27B/35B/H3/Qwen-Image 2.1 等重模型，4GB 保留 `Qwen3.5 4B` 等轻量兜底；8GB+8GB 因内存低于 H3 最低 16GB 需求在所有入口过滤 H3；8GB+16GB 图像仅保留 SDXL；8GB+32GB 图像/视频自然选到 `Qwen-Image 2.1 INT8` 与 `MiniMax H3 Ref2VA 33B NVFP4` 且 H3 零写盘；24GB+16GB 的 H3 文案按实际 16GB 内存提示「每镜约 6GB 写盘（spill）」，不套用 32GB 零写盘模板；内存标签按就近取整显示 32GB/16GB。
- **非 CUDA（AMD/Intel/Apple/CPU）保守回退**：个性化建议、bundle 与 trial 不出现 CUDA 专属模型名；无适配方案时明确显示「暂无已适配的一键方案」并给出保守可用回退，不显示空白故障态；`lifecycle/core/recommender.py` 的独立 fit 与排序已委托统一引擎并保留空闲显存警告。
- **数据与目录核对**：`model_catalog.json` 升 v13，H3 NVFP4 与 Qwen-Image 2.1 INT8 标记 `downloadable: true`，H3 补 `requires_pagefile_gb: 6.0`；保留 Hunyuan3D 已删、目录与档案名称/ID/量化/磁盘文件一致，不混入不存在权重。

### Tests

- 新增/重写 `tests/test_v0304_recommendation_matrix.py`：21 组 CUDA 矩阵跨入口一致性、非 CUDA 保守回退与禁用词扫描、跨档模型/bundle 唯一性、不足四档必须说明「不硬凑」、8GB+8GB 无 H3、24GB+16GB 写盘提示、133 条档案 schema/hash 校验与 overlay 证据来源测试。
- 同步更新 `test_personalized.py`、`test_tiers.py`、`test_model_trials.py`、`test_v0210_audit_fixes.py`、`tests/lifecycle/test_catalog_recommender.py` 等；受影响回归 13 个测试文件 **255 passed**（日志 `dist/verify-v0.30.4/affected-regression.log`），改动模块 `ruff check` 与 `mypy` 通过（5 个核心模块 0 错），`check_version.py v0.30.4` 一致。

### Changed

- 版本统一升至 `0.30.4`：`LocalAIHub.version.txt` 数字版本字段 `(0, 30, 4, 0)`、`pyproject.toml`、`config.py`、安装器、README、USER_GUIDE、DESKTOP 与协作广播板同步更新；`release_security.py` 关键文件清单加入 `data/model_profiles.json`、`hardware_profiles.json`、`tiers.json`。
## [0.30.3] - 2026-12-30

### Security

- **AI 3D 脚本沙箱（P0-1）**：移除 runner 中的 `exec()` 与完整 `builtins` 暴露，改为受限 AST 解释器（仅白名单语句/表达式/安全内建/`math`/`mathutils` 构造器），动态与静态双重禁止全部下划线/反射属性（`__class__`、`__bases__`、`__subclasses__`、`__globals__`、`__builtins__`、`__getattribute__` 等）及 `bpy.ops` 别名引用；`bpy.ops` 算子只允许 AST 字面链 `bpy.ops.<category>.<op>` 白名单调用。
- **AI 3D 服务端审批令牌（P0-1）**：新增 `Ai3dService.approve()` 与 `POST /api/ai3d/approve`，签发绑定 `plan_id` 的一次性审批令牌（仅保存 SHA-256 哈希，执行开始时持久化消费）；`execute()` / `POST /api/ai3d/execute` 不再信任请求体 `approved=True`，必须携带有效且未使用的 `approval_token`；桌面执行按钮先调用服务端审批。
- **启动对账跨进程所有权（P0-3）**：`drama/store.py` 对账改用 `OwnershipManager.acquire_deployment("drama-task-<id>")`，`drama/pipeline.py` 运行任务前获取并在 finally 释放锁；`agent_mode.py` 运行/恢复同样使用 `agent-<id>` 锁，抢不到锁的 queued/running 任务一律跳过，不再误杀另一进程仍在执行的任务；`progress` 写入前 `setdefault` + 类型校验，损坏记录不再让启动崩溃。
- **主 API 默认本机令牌（P1-1）**：生产入口（CLI `serve` / lifecycle app 默认工厂）在未设置 `LAH_API_TOKEN` 且无持久化令牌时自动生成并私有保存本机令牌（`security.api_token` + `api_token_auto_generated` 标记，显式环境变量/用户设置优先并可轮换）；仅回环自动启用，非回环仍要求显式令牌；终端不打印明文令牌，浏览器启动 URL 片段自动带入令牌。
- **密钥回显收敛（P1-1/P1-2）**：`coding_tools.overview()` 不再返回明文 `api_key`（改为空字段 + 已设置标记 + 末四位提示，桌面留空保持原密钥）；`external_mcp` 概览对 `env` 中 KEY/TOKEN/SECRET/PASSWORD 等敏感值统一脱敏；内置 MCP HTTP 桥强制使用独立随机令牌（`LAH_MCP_HTTP_TOKEN` 可覆盖，持久化到私有的 `mcp_http_token`）；`features.mcp_write_access` 与工具注册表 `allow_write` 默认改为关闭/False，写操作需显式开启。
- **凭据落盘与导出脱敏（P1-3）**：`fsutil` 新增私有原子写与 Windows `icacls /inheritance:r` 私有 ACL（仅当前用户、SYSTEM、Administrators；非 Windows 降级 0600），settings / endpoints / open_webui / external_mcp 及 `.bak` / 临时文件统一使用；备份/诊断/日志把 `network.proxy`、`community.proxy` 等 URL userinfo 脱敏为 `***@`；导出文件默认脱敏，显式包含密钥的导出文件使用私有 ACL。

### Fixed

- **漫剧视频主线接入 H3 NVFP4 / tela 0.6.1（P0-2）**：新增 `drama/h3_tela.py` 与 `TelaH3Provider`，按本机 RTX 5060 8GB+32GB 实测配方构造并执行：`tela render --checkpoint minimax-h3-ref2va-nvfp4.safetensors --quant dit=nvfp4 --lora minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors:1:branch --size 960x544 --frames 107 --steps 4 --cfg 1.0 --sampler euler --vram-budget 8gb --spark on`；实测 67.4/83.8s、写盘 0.00GB、spill 0MB。旧 INT8 权重不再被选择，禁止 Wan/LTX 作为主线替代；缺少 tela/NVFP4 或缺少真实首帧时明确失败关闭（不会把占位 SVG 或缩放 PNG 当视频）。
- **假兜底移除（P0-2）**：`workflow_graph.resolve_pack_graph()` 不再返回 `fallback_workflow` 图，改为空图 + `fallback_used/simulated` + 错误（失败关闭）；`workflow_packs.json` 移除视频/超分 PNG 兜底并更新视频包为 H3 NVFP4 主线；内置白模占位包显式 `simulated=true`；ComfyUI 适配器拒绝把非视频产物当作 video/upscale 成功；`pipeline` 视频请求携带 960×544/107 帧/4 步/CFG 1.0/quant/lora/seed，占位关键帧跳过 tela，无真实视频源时跳过超分。
- 测试同步新增/调整：`tests/test_v0303_batch1_security.py` 覆盖恶意脚本与审批令牌一次性、跨进程双实例对账（drama/agent_mode）、密钥脱敏与 Windows `icacls` 私有 ACL、代理 userinfo 脱敏、tela argv 与失败关闭、legacy fallback 禁止提交；并更新受默认安全策略影响的既有测试。

### Changed

- 版本统一升至 `0.30.3`；更新 README 下载区与协作记录。
## [0.30.2] - 2026-12-30

### Fixed

- **模型测试向导图像配套模型误显 Stable Diffusion XL**：按本机 8GB 显存 + 32GB 内存实测口径，`Qwen-Image 2.1 INT8` 为实际出图 / 首帧主模型（`qwen_image_2.1_int8_convrot.safetensors` 6.76GB + `qwen3.5-9b` 文本编码器 8.82GB + VAE 0.63GB），环境清单已注明「出图 / 首帧主模型」。根因：`model_trials.py::_bundle_names()` 没有对图像做与视频同等的最优配方覆盖，且 `_trial_installed_map()` 未识别本机 Qwen ComfyUI 权重时 planner 退回 SDXL。现新增 `QWEN_IMAGE_DISPLAY_NAME = "Qwen-Image 2.1 INT8（本机）"`，`_bundle_names()` 新增 `prefer_qwen_image`（与 H3 同一硬件判断：CUDA、显存 ≥8GB、内存 ≥30GB），balanced / hard / extreme 等所有含 image bundle 的档位统一显示 `Qwen-Image 2.1 INT8（本机）`；easy 档原本无 image 则保持无；16GB 机器不推 Qwen。
- 测试同步：`tests/test_model_trials.py` 断言 8GB+31.4GB 下 balanced / extreme 等所有含 image 的 bundle 均为 Qwen 且不含 Stable Diffusion XL、16GB 机器不出现 Qwen；原有四档视频为 H3、榨干档不写盘断言保留。
- **模型测试向导多模型去重**：用户反馈同一模型出现在多个档位、无法让用户自行对比选择；新增 `_dedupe_trial_cards()` 使同一 `model_id` 全局只保留在一个档位（每档先保留一个不重复模型，再按档位补充唯一候选，每档最多 3 个），新增 `_tier_resource_summary()` 按去重后配置汇总资源标签。8GB+32GB 输出变为 easy=[qwen3.5-4b]、balanced=[gemma4-e4b, qwen3.5-9b]、hard=[qwen3.6-35b-a3b, qwen3.8-27b]、extreme=[qwen4-35b-a3b]；16GB 硬件同样无跨档重复。
- **实测加载占用与输出节选**：`benchmark.query_ollama_loaded_model()` 读取 Ollama `/api/ps` 的 `size` / `size_vram`，换算 `loaded_total_gb` / `loaded_vram_gb` / `loaded_ram_gb`（仅本机尝试，失败静默跳过）；引导跑分完成合并真实加载占用；桌面结果卡新增「实测加载占用：显存 x GB · 内存 y GB」（无实测回退「资源判定：...」）与「输出节选：...」；标题改为「可选：实测多种文本模型」，说明同一模型只出现一次、可同时勾选多个对比，页脚提示结合输出节选、实测加载占用与耗时选择。
- 测试同步：`tests/test_model_trials.py` 增加唯一模型与实测加载占用/输出节选断言；`tests/test_review_features.py` 增加 `/api/ps` 查询测试；`tests/test_onboarding_desktop.py` 更新标题断言；受影响回归 13 个文件 **223 passed, 1 warning（74.06s）**。

### Changed

- 版本统一升至 `0.30.2`；更新 README 下载区、USER_GUIDE 与协作记录，补充图像配套 Qwen-Image 2.1 INT8（本机）、模型去重与实测加载占用/输出节选口径及根因说明。
- 本版本仅包含模型测试向导图像配套模型修复与受影响回归，不重复改动 v0.30.0 / v0.30.1 已发布功能。

## [0.30.1] - 2026-12-30

### Fixed

- **模型测试向导视频配套模型误显**：`model_trials._bundle_names()` 新增 `prefer_h3_video` 支持。当硬件为 CUDA、显存 ≥8GB、内存 ≥30GB 时，模型测试向导所有档位的视频配套模型统一显示为 `MiniMax H3 Ref2VA 33B NVFP4`，不再沿用 LTX-Video 2B / Wan 2.2；与 8GB+32GB 实测口径一致。根因：上一轮 H3 适配只更新了个性化建议与生命周期引导，遗漏了 `model_trials.py` 的配套模型显示。
- **8GB+32GB 榨干档误标「可能写入磁盘」**：`tiers.evaluate_model()` 对允许磁盘流式的 hard / extreme 档位在内存 ≥30GB 时按实际可用系统内存计算 `ram_offload`，不再套用 16GB 参考机的 12.5GB 上限；8GB+32GB 下榨干档的 Qwen4 / Qwen3.6 / Qwen3.8 及 H3 配套均为「内存卸载 · 不写盘」，不再误标 SSD 流式写入。根因：上一轮只调整了推荐口径，漏掉 32GB 机器的内存卸载预算。
- **社区实测内存分桶误显 24GB**：`onboarding.py` 的 `community_gpu.ram_bucket` 由向下取整改为就近 8GB 分桶，本机 31.7GB 实测环境显示为 `32GB`，不再显示 `24GB`。
- 测试同步新增/调整：`tests/test_model_trials.py` 覆盖 8GB+31.4GB 时四档视频配套均为 H3、榨干档不写盘、社区实测内存桶为 `32GB`；`tests/test_tiers.py` 将 bold 候选边界模型调整为 80GB，验证在新内存规则下仍仅在「内存 + 流式上限均不足」时标记 bold。

### Changed

- 版本统一升至 `0.30.1`；以本机 RTX 5060 Laptop 8GB + 32GB 实测口径为准：MiniMax H3 Ref2VA 33B NVFP4 单镜 67.4–83.8 秒、写盘 0.00GB、spill 0MB；文档与协作记录同步更新。
- 本版本仅包含模型测试向导 / 资源判定 / 社区内存分桶修复与回归验证，不重复改动 v0.30.0 已发布功能。## [0.30.0] - 2026-12-30

### Added

- **专业模式「Open WebUI 兼容前端」**：新增可选外部前端地址配置/连通性测试与一键打开入口；新增默认关闭、仅监听 `127.0.0.1` 的受保护本地 OpenAI 兼容桥接（Bearer token / `X-API-Key` 鉴权，`GET /v1/models` 与 `POST /v1/chat/completions`，支持流式 SSE 与非流式），真实转发到 `WorkbenchService` 的本地文本模型。不内置、不捆绑、不复制 Open WebUI；完整 token 只保存在本机并仅支持本机界面复制到剪贴板，状态/API 只返回末 4 位提示。新增服务 `lifecycle/services/open_webui.py`、路由 `lifecycle/api/routes_open_webui.py` 与桌面页面 `desktop/pages/open_webui.py`。
- **专业模式「AI 3D 建模（Blender bpy）」**：自然语言需求 → 真实文本模型（本地模型或已启用 OpenAI/Ollama 端点）规划生成 bpy 脚本 → 只读脚本预览 → 显式确认 → 独立 headless Blender（`--background --factory-startup`）真实执行 → 渲染预览图并导出 `.blend / .glb / .obj`；支持连续自然语言修改、自动探测/manual 配置 Blender 路径、超时/取消、执行前备份与失败/取消/超时自动恢复、清晰错误日志；新增服务 `lifecycle/services/ai_3d.py`、路由 `lifecycle/api/routes_ai_3d.py` 与桌面页面 `desktop/pages/ai_3d.py`。
- 新增自动化测试 `tests/test_v0300_open_webui.py`、`tests/test_v0300_ai_3d.py`、`tests/test_v0300_desktop_new_pages.py`，覆盖受保护桥接鉴权与流式协议、AI 3D 脚本白名单、审批/路径隔离/备份恢复，以及简单/专业模式入口分层与新页面离屏交互。
- 新增文档 [`docs/OPEN_WEBUI.md`](docs/OPEN_WEBUI.md) 与 [`docs/AI_3D.md`](docs/AI_3D.md)，如实说明已实测范围与未验证边界。

### Changed

- **彻底移除独立通用聊天入口与页面**：简单模式首页删除「和 AI 聊天」卡片，引导用途卡改为「文本与写作」；简单模式画图工作台移除聊天 tab/输入框/聊天空态，只保留简化画图流程；专业模式工作台选中文本模型时不再显示聊天表单，改为说明卡并提供前往「Open WebUI 兼容前端」按钮；历史与「我的作品」不再展示聊天会话/对话分类。`WorkbenchService` 的底层文本推理、会话 CRUD、流式接口与 HTTP 路由完整保留，供 AI 漫剧、交给 AI、模型测试、AI 3D 建模与 Open WebUI 桥接复用。
- **简单/专业模式分层**：简单模式不暴露 Open WebUI、AI 3D 建模（Blender）、ComfyUI、MCP/端点等复杂界面，保留引导、模型部署、简化画图、AI 漫剧、交给 AI 等核心流程；专业模式工作台分组新增「AI 3D 建模」与「Open WebUI 兼容前端」入口并注册页面元信息；沿用「专业模式」名称。
- 更新 README、USER_GUIDE、ARCHITECTURE、DESKTOP 与文档索引，补充新能力入口、模式边界、应用内文案与相关 UI 断言；版本统一升至 `0.30.0`。

### Security

- Open WebUI 桥接严格绑定 `127.0.0.1`（禁止 0.0.0.0/局域网）、默认关闭、所有 `/v1/*` 请求强制 Bearer token 鉴权、请求体上限 1 MB，不在状态/日志/错误中返回完整密钥或堆栈。
- AI 3D 生成脚本经 AST 强制白名单（仅 `bpy/mathutils/math` 导入，禁止文件读写、联网、子进程、删除/卸载、外部资产、导入导出算子与路径穿越/盘符绝对路径）；项目 ID 与产物路径限制在 `outputs/ai_3d/<项目>`；执行必须 `approved=true` 且匹配最新 `plan_id`；超时/取消终止 Blender 进程树并恢复备份。

## [0.29.6] - 2026-12-29

### Added

- **真实实测驱动 H3 NVFP4 推荐**：新增 `h3_reference.py`，按 RTX 5060 Laptop 8GB + 32GB 实测统一 MiniMax H3 Ref2VA 33B NVFP4（11.95GB）+ turbo LoRA（1.82GB）+ tela 0.6.1（`--vram-budget 8gb --spark on`）口径：960×544 / 107 帧 / 4 步 / CFG 1.0 / 单镜 67.4–83.8 秒、写盘 0.00GB、spill 0MB；8GB+32GB 首推 NVFP4，8GB+16GB 退回 LTX-Video 2B 并提示 H3 每镜约 6GB spill，4/6GB 显存不推荐 H3；旧 INT8 19.53GB（108.8–144.6 秒、每镜写盘 10–17GB）仅作兼容备选并排在 NVFP4 之后。个性化推荐、生命周期引导/目录、核心目录（v12）与桌面推荐卡同步更新。
- **榨干档保留大胆候选**：`extreme` 档不再仅因显存/内存紧就判不可用或隐藏，按真实瓶颈标注「显存不足，可能无法运行」或「内存不足，可能写入磁盘」，保留 `disk_stream` / 页面文件 / 真实磁盘余量检查与「仅实际走磁盘流式才显示可能写入磁盘」口径；向导旧 Recommender 接入 `allow_bold`（仅 max/extreme 档）并补齐 extreme 排序与 `FIT_RANK`。
- **测试向导顺序重排**：完成页先展示「本次已选 / 已就绪模型」，再按「标题说明 → 模型/档位勾选 → 选择摘要与测试按钮 → 进度/结果/上传」排列；去掉「先测再决定」，补充已取消/失败/部分完成的运行级提示。
- **新手引导「我都要做」与专业模式全选用途**：简单模式用途页新增醒目「我都要做」大卡，点「全部选上」一次勾选「和 AI 聊天 + 画一张图 + 做 AI 漫剧」（提交真实用途 id `text_code / image / drama`，不新增虚拟用途，简单模式仍跳过 3D / Blender 可选组件）；三项已选时显示「已全部加入」，仍可取消单项或重新选择，重跑引导会重置阶段与选择避免停在完成态。专业模式用途页新增「全选所有用途」，自动排除与文本/图像/视频重复的「轻量体验」组合，避免重复下载。
- **AI 漫剧分环节本地 / 云端模型路由**：每个项目可在 `settings.stage_routing` 中为 `script / assets / keyframe / voice` 分别选择本机或云端模型（`whitebox / video / upscale / compose` 固定本机）；云端适配器覆盖 OpenAI 兼容文本（`/chat/completions`）、图像（`/images/generations`，支持 `b64_json` 与公网 `url` 下载）与配音（`/audio/speech`）。
- 新增 `GET /api/drama/projects/{project_id}/routing` 与 `PUT /api/drama/projects/{project_id}/routing/{stage}`，返回脱敏端点视图与可选模型，不返回任何 API Key。
- 专业模式新增「分环节模型路由」卡片：逐环节切换本机/云端、选择外部服务与模型；启用云端前二次确认并持续显示素材外发警示。简单模式保持轻量，仅在存在云端路由时显示一行提示。

### Fixed

- **引导与专业用途交互**：专业模式用途卡选中后仍可点击取消，全选后提供「清空全部用途」，0 项时显示原因并拦截下一步；简单模式启动失败会保留错误并重试，测试向导启动增加大下载确认与过期回调防护。
- **其他界面操作逻辑**：漫剧镜头重跑/角色拍板增加忙态防重复、重试不再重复新增集数、空项目提示；设置删除外部服务/清空新闻缓存/清除访问令牌增加二次确认；模型广场专业卡展示已安装/部署中状态并禁用硬件不满足的一键部署；反馈预览与 OAuth 绑定防重复；部署完成不再强制拉走已切换页面的用户；运行时设置按分区加锁，不再静默丢弃其他分区保存。
- **关闭到托盘后二次启动白屏**：主实例改为监听按 `data_dir` 唯一命名的 `QLocalServer`，次实例通过 `QLocalSocket` 发送 `show` 命令，由 GUI 线程调用 `MainWindow.show_main_window()` 恢复窗口并强制重绘；裸 Win32 `ShowWindowAsync` fallback 现在只允许用于可见/最小化窗口，不再对隐藏到托盘的 Qt 窗口直接显示。启动阶段竞态通过提前监听 + IPC 重试覆盖，退出时清理 socket。

### Security

- 云端凭据只保存在本机 `EndpointService` 数据目录，项目 JSON、导出包、日志与 API 响应均不保存或回传 `api_key / secret / token / authorization` 等敏感字段；保存路由时只保留 `mode / endpoint_id / model / voice`。
- 云端端点必须为已启用的公网 OpenAI 兼容服务；本机/局域网地址不可作为云端端点，本地 LLM 自动探测也不会误选公网端点。
- 云端路由失败（端点缺失、停用、私网、模型为空或调用失败）直接报错，绝不静默回退本地模型或占位预览；云端图像返回的下载 URL 同样限定公网 http(s)。

### Changed

- **AI 漫剧简单/专业模式分流**：简单模式一键生成省略 `whitebox` 白模预演阶段并标记为 `skipped`，准备清单不再要求白模能力，简单引导跳过 3D / Blender / blender-mcp 可选组件；专业模式保留完整白模预演与工作流绑定。流水线 `continue_project` / 服务层新增可选 `skip_stages` 参数，默认行为不变。
- **公开文档与社区健康度整理**：重写 `README` 索引的用户指南、桌面端说明、架构说明、开发指南、CLI 使用指南、分支规范与安全策略，补充 `CODE_OF_CONDUCT.md` 与 `docs/README.md` 文档索引；旧版 `app/` / `web/` 架构文档标注为历史参考，避免与当前 `src/local_ai_hub/` 桌面版结构混淆。
- **GitHub 公开面维护**：启用 Discussions（Issue 模板「项目讨论」入口恢复可用）、关闭未使用的 Projects 页、开启合并后自动删除分支，并为 `main` 增加防删除 / 防强推规则；CI 增加顶层 `permissions: contents: read`。
- **CI 与桌面依赖下界**：移除在 PR 上持续因 16 个 Windows 专用用例失败而标红的 macOS 全量测试任务（CI 聚焦 Windows 主平台，其他平台核心 CLI / API 为尽力兼容）；同步将 `requirements-desktop.txt` 下界提升至当前验证版本（PySide6-Essentials ≥6.12.1、pyinstaller ≥6.22.3、imageio-ffmpeg ≥0.8.2）。
- 更新 `pyproject.toml` 项目描述，使其与公开主页定位一致。

## [0.29.5] - 2026-12-29

### Fixed

- **CI / Release 根因修复**：`pyproject.toml` 移除与 PEP 639 `license = "AGPL-3.0-only"` 冲突的 `License :: OSI Approved :: GNU Affero General Public License v3` classifier；`uv.lock` 从官方 `https://pypi.org/simple` 重新解析并同步 `requirements-dev.lock`，`scripts/check_locks.py` 校验一致（依赖版本保持稳定，仅 `httpx` 随官方 PyPI 锁定到可用版本）。
- **发布工作流不再创建残缺 Release**：`.github/workflows/release.yml` 改为 `workflow_dispatch` 的 **Build Artifacts**，`permissions.contents: read`，构建 sdist/wheel 后仅上传 workflow artifacts（`python-package-dist`），不再在 push tag 时创建仅含源码包的 GitHub Release；正式 Release 统一由本地签名流程上传安装包与完整校验资产。

### Added

- **AGPL 合规附档**：Windows 安装包安装目录随附 `LICENSE`、`THIRD_PARTY_NOTICES.md` 与 `SOURCE.txt`（标注对应 `v0.29.5` 源码 tag 与 AGPL-3.0-only 说明），安装器安装后自检上述文件；仓库根目录新增 `SOURCE.txt`。

### Changed

- **公开主页与文档整理**：重写精简 `README.md` 为面向新访客的开源主页（下载安装、SHA-256、系统要求、核心功能、快速开始、文档索引、安全与云服务边界、许可证），移除过时的 v0.20/v0.21 截图与版本摘要堆叠；公开文档清理真实 Supabase 项目 ref 与内部运维口吻，统一为可选自托管说明；更新 Issue 模板的版本占位、操作系统选项与功能分类。
- **云服务页与导航测试**：修复专业模式云服务页顶栏标题回退为 `cloud` 的问题；未配置时显示「未配置（可选）· 不配置也能完整使用本地功能」，并同步导航分组/顺序断言与界面断言确认不崩溃。
- 更新 README / 安装器 / 云服务页相关测试断言；GitHub 仓库 topics 移除 `mit-license`、补充 `agplv3` 等准确标签，并启用 vulnerability alerts、Dependabot alerts 与 private vulnerability reporting（Profile 置顶仍需在 GitHub 网页手动切换）。

## [0.29.4] - 2026-12-29

### Changed

- **收敛为单一 GitHub 主仓**：`i-am-cie/local-ai-hub-next` 成为唯一源码仓、唯一发布仓与唯一下载入口（仓库名保持不变，避免旧链接与更新链风险）；主仓 README 顶部新增下载与安装区：最新版本、GitHub Releases 安装包与图床镜像、SHA-256、系统要求、简短功能/快速开始、文档入口与 AGPL-3.0-only 许可证。
- 全项目移除展示仓主下载引用：`settings.py` 的 `DOC_FALLBACK_URLS` 改为主仓 `main` 分支文档 blob 链接（`docs/USER_GUIDE.md` / `docs/USAGE.md`），移除 `SHOWCASE_URL`；`community.py` 的 `USER_AGENT`、模型目录内 Local AI Hub 入口、`pyproject.toml` 的 Homepage/Repository/Issues、安装器 `AppPublisherURL/AppSupportURL/AppUpdatesURL` 全部改指主仓。
- 发布流程与 `latest.json` 的 `download_urls` 保持指向主仓 Release 资产与图床镜像（`make-release-assets` 默认 canonical URL 即主仓），旧版自动更新继续从主仓 `releases/latest/download/latest.json` 与既有清单获取更新。
- 展示仓 `local-ai-hub-showcase`：README 顶部改为明确合并/前往主仓下载的说明，保留既有 Release 与旧资产避免已安装用户更新链立即失效；随后通过 GitHub API 将仓库归档为只读、不再维护，不删除仓库避免旧链接 404。
- 示例/Profile：检查并处理 GitHub Profile 置顶与简介/README 中的展示仓链接。
- 测试更新设置页/文档回退/仓库链接断言；README / CHANGELOG 同步。

## [0.29.3] - 2026-12-28

### Fixed

- **GitHub Star 链接改回开源源码仓**：`desktop/links.py` 的 `GITHUB_REPO_URL` 改为 `https://github.com/i-am-cie/local-ai-hub-next`；左侧栏「去 GitHub 点个 Star」、专业/简单模式引导完成页「去项目点个 Star」、tooltip 与打开失败 toast 全部指向源码仓。
- 设置页「复制仓库链接」同步指向源码仓；远程文档回退（`DOC_FALLBACK_URLS`）单独使用 `SHOWCASE_URL` 展示仓，不与 Star/源码链接混用；设置页「关于」许可证徽标由过期的 MIT 更正为 AGPL-3.0-only。
- 展示仓 `local-ai-hub-showcase` README 增加源码仓库与 AGPL-3.0-only 许可证说明（链接源码仓对应 tag），页面仍仅放安装包与校验文件。
- 测试新增设置页源码/展示链接分离断言并更新 Star URL 断言；README / docs 同步。

## [0.29.2] - 2026-12-28

### Changed

- 简单模式侧栏移除一级「工作台」（9 项收敛为 8 项：首页 / 交给 AI / 我的作品 / 模型下载 / AI 漫剧 / 问题与建议 / 云服务 / 设置）；专业模式保留「工作台」分组与工作台/编程接入不变。
- 简单模式默认落点改为首页（专业模式仍为工作台）；引导跳过/完成在简单模式回首页。隐藏的工作台仍保留在 `PAGE_MODULES`，可继续从首页「和 AI 聊天」「画一张图」「做 AI 漫剧」及已安装模型「打开使用」等按钮进入，进入时不显示错位高亮，点击首页可返回。
- 简单模式工作台隐藏重复的「AI 漫剧」胶囊与「AI 漫剧创作」卡片入口（仅保留聊天/画图任务切换）；AI 漫剧首页卡片仍直接进入 `drama`，专业模式 ComfyUI 漫剧卡片保持原样。
- 清理简单模式「去工作台」重复引导文案：首页小提示、模型下载已安装模型卡片（按钮改为「去使用已安装模型」，仍打开可用的聊天/画图使用页）、我的作品空态（简单模式「开始聊天或画图」）、新手引导等待文案改为回首页。
- 更新双模式 UI、简单工作台、模型卡、首页导航与引导相关测试断言，README / docs 同步。

### Tests

- 聚焦 UI 回归：v0.29.2 变更覆盖侧栏简单/专业差异、隐藏工作台无错位高亮与首页返回、简单工作台无漫剧重复入口、专业模式保留、首页卡片导航、模型卡与简单引导落点。

## [0.29.1] - 2026-12-28

### Changed

- 简单模式首页卡片、Agent 页面主标题、侧栏一级入口、页面元信息/描述与相关提示文案中的「交给 AI 做事」统一更名为更简洁的 **「交给 AI」**；说明文案含义不变，主名称不再使用旧叫法。
- 同步更新测试断言（确认页面文本含「交给 AI」且不含旧称）、README 与历史文档中的名称引用。

## [0.29.0] - 2026-12-28

### Added

- **账号与云服务 MVP（可选、本地优先）**：新增 `src/local_ai_hub/cloud.py`（`CloudService`）与 `lifecycle/api/routes_cloud.py`，并在简单/专业模式侧栏新增「云服务」页（`desktop/pages/cloud.py`）。未配置或离线时所有本地功能照常可用，云操作只返回明确错误提示。
- **账号**：可选 Supabase Auth 邮箱+密码注册/登录/刷新/退出；access/refresh token 仅以 Windows DPAPI 加密写入 `data/cloud/session.bin`（非 Windows 回退为带前缀编码并在状态中如实标注），不写明文日志、不由 API 返回；客户端只接受公开 anon/publishable key，拒绝 `service_role` 与非法主机。
- **配置同步**：仅白名单字段（`mode`、`ui.theme`、`ui.animations`、`features` 布尔开关、`assistant.model_uid`），明确排除 API key/token/代理/绝对路径/日志/密码；按 `user_id + device_id` 同步，冲突按 `updated_at` 最后写入，可列出设备并手动恢复指定设备，本地配置始终可离线使用。
- **任务历史**：Agent 任务摘要（标题、状态、引擎、产物文件名、时间）同步云端，自动去除本机绝对路径与日志内容；支持跨设备查看与删除。
- **远程查看/手机端有限控制 MVP**：桌面端生成 6 位一次性配对码（10 分钟过期、最多 5 次尝试、服务端只存哈希，界面只显示一次）与手机链接；`src/local_ai_hub/static/mobile/index.html` 响应式深色手机网页可查看任务并发送允许指令（暂停/继续/取消/审批已有任务），桌面轮询执行并回执；禁止任意 shell 或下发布料之外的指令。
- **团队共享工作区**：`workspaces / workspace_members / workspace_tasks / workspace_audit` 表；安全定义者函数 `is_workspace_member` / `is_workspace_owner` 防递归与越权；所有者创建/轮换邀请码（仅哈希+过期）/调整角色/移除成员；成员可共享任务摘要与产物元数据（自动去除本机路径）；写操作走 RPC 并带频率/大小限制，邀请、角色变更、成员变化与任务共享均写审计。
- **公开迁移** `supabase/migrations/20261228_cloud_v0290.sql`（幂等）：建表、所有私有表启用 RLS 与明确策略、`REVOKE/GRANT`、限流表与 `cloud_rate_hit`、认证 JWT 仅由 Supabase 校验；手机端配对/查看/发指令走短时配对令牌 RPC 与 RLS 校验。
- **测试**：新增 `tests/test_v0290_cloud_service.py` 9 项全部使用本地 mock（不访问真实 Supabase），覆盖 DPAPI 存储与服务密钥拒绝、白名单、同步冲突/手动恢复、路径脱敏、配对过期/尝试次数/撤销、命令白名单与限流/过期、工作区角色/RLS/邀请过期/审计、桌面云服务页与手机页。

### Known boundaries

- 迁移以公开 SQL 提供（`20261228_cloud_v0290.sql`），需在自托管 Supabase 项目的 SQL Editor 中手动应用（见 `docs/CLOUD.md` 与 `docs/SUPABASE.md` 11.7）；未配置云服务时全部本地功能完整可用。
- 桌面端显示配对链接（`二维码/链接` 中的链接形式），未内置二维码图片生成；手机需能访问桌面端配置的 `mobile_base_url`。
- 远程控制为显式轮询 MVP（非推送）；单次轮询最多处理 10 条、待处理最多 5 条、每分钟最多 20 条。

## [0.28.0] - 2026-12-28

### Added

- **签名可信快照（trust snapshot）**：新增 `src/local_ai_hub/trust_snapshot.py`，定义 `schema="lah.trust_snapshot"` 的 JSON envelope（`schema / version / generated_at / expires_at / payload`），复用现有 Ed25519 密钥做域分离签名（前缀 `lah-trust-snapshot-v1:`）。客户端严格校验签名、schema、大小上限（2MB）、有效期、单调版本（记录最高版本，拒绝回滚）；验签失败绝不覆盖缓存；缓存以临时文件 + `os.replace` 原子写入数据目录 `trust/`；离线回退最近一次已验签缓存或包内已签名初始快照；URL 与公钥可配置（`LAH_TRUST_SNAPSHOT_URLS` / `LAH_TRUST_SNAPSHOT_URL`），默认指向源码仓 GitHub Release 的 `trust-snapshot.json` + `.sig`。新增路由 `GET /api/v1/trust-snapshot`、`POST /trust-snapshot/refresh`、`GET /trust-snapshot/recipes`、`GET /trust-snapshot/index`。
- **硬件实测库扩展**：`model_trials.anonymized_upload_rows` / `post_benchmark_upload` 上传白名单新增 `quant`、`gpu_key`（规范显卡型号 slug）、`gpu_label`（仅探测到的显示型号）；严格拒绝 serial/UUID/hostname/用户名/路径样式文本（异常回落 `unknown`），额外字段一律丢弃。新增幂等迁移 `supabase/migrations/20261228_trust_snapshot_v0280.sql`：新增列与约束、RLS 仅 INSERT、列级 grant、无 SELECT/UPDATE/DELETE；聚合 RPC `model_benchmark_rankings(p_model_ids, p_gpu_key, p_min_samples)` 按 (gpu_key, RAM 档, quant, model_id) 返回样本数/均值/中位数/吞吐/TTFT/耗时，最小样本阈值强制 3（可提高到 5），输出小样本组直接不返回；旧 `model_benchmark_stats` 保持兼容（样本 ≥3）。客户端新增 `fetch_benchmark_rankings` 并在二次过滤小样本。
- **兼容配方**：快照 `payload.recipes` 由私有发布器基于 `gpu_catalog / model_catalog / tiers` 与实测聚合生成；客户端 `merge_recipes` 仅在快照已验签且未过期时覆盖/合并本地安全默认值（附带来源版本与更新时间），未验签/过期不覆盖。引导实测选项返回 `community_rankings`、`community_gpu`、`trust_recipes`、`recipe_source`、`trust_snapshot`，并合并进各档位配置 `trust_recipe`。
- **Skill/MCP 可信索引与黑名单**：快照新增 `skill_index`、`mcp_index`、`blacklist`（id/name/repo/url/version/commit/sha256/stars/score/audit 状态与发现/权限/更新时间；黑名单支持 repo/url/sha256/commit/id/name 匹配）。Agent 模式搜索优先展示审核通过项并标注「审核通过 / 未审核」，过滤黑名单；安装技能、登记 MCP 前强制查索引：黑名单直接拒绝（不发起网络请求），未审核来源默认拦截，仅在 `second_confirmed` 二次显式确认后允许并标记「未审核」；通过后仍执行本地 SHA-256、解压防穿越与 `SKILL.md` 静态审计；计划项标题/风险标注可信索引状态。
- **桌面 UI**：引导/实测页新增「同显卡 + 内存 + 量化：社区实测排行」卡片，展示样本数、均值/中位数与可信快照版本/更新时间；无样本时明确显示「暂无…不使用伪造数据」；离线过期缓存标注。安装包内置一份已签名初始 `trust_snapshot.json` + `.sig`（随 `local_ai_hub/data` 打包），构建/发布时由私有服务端发布器生成版本递增的新快照与签名并作为源码仓 Release 资产上传。发布器、私有精选索引数据、聚合脚本与服务 role key 仅存放在服务端私有目录/环境变量（`secrets/` 已忽略，不进公开源码仓与安装包）。

### Tests

- 新增 `tests/test_v0280_trust_snapshot.py`（7 项，全部 mock 网络）：Ed25519 域分离签名与验签、篡改、错公钥、错 schema、过期；旧版本回滚拒绝、缓存原子写（含 `os.replace` 失败回滚与无临时文件残留）、离线缓存回退、内置初始快照回退、过期缓存不覆盖配方；benchmark 上传字段白名单与隐私（hostname/路径/序列号不出现）、异常 GPU 名回落、排行最小样本过滤与客户端二次过滤；可信索引命中、黑名单拦截（安装前不联网）、未审核需二次确认、审核通过项安装与本地静态审计、MCP/技能搜索标注、Agent 计划项「未审核」标签；引导社区排行卡片「暂无样本」/有样本/来源版本 UI 渲染。
- 聚焦回归（v0.27.1/v0.27.0 Agent、v0.28.0、model_trials、引导桌面/服务、UI、API lifecycle）**135 passed**。
- 已知边界：`20261228_trust_snapshot_v0280.sql` 作为可直接执行的公开迁移交付，需在自托管 Supabase 项目中手动应用；本版签名快照的 `benchmarks` 为空（默认未拉取服务端聚合数据），客户端排行在配置 Supabase 或后续发布器聚合后才有样本；私有发布器位于 `secrets/trust_publisher.py`（不随公开仓/安装包分发）。

## [0.27.1] - 2026-12-28

### Changed

- **Agent 模式真实执行（不再只是交接）**：新增统一引擎适配器 `lifecycle/services/agent_engines.py`（`EngineRegistry` + Claude Code / Codex / OpenCode / DSH / OpenClaw），优先检测本机已安装并登录/配置可用的外部引擎，按其实际 CLI 帮助核实非交互参数（Claude Code `2.1.358`：`-p ... --output-format stream-json --verbose --permission-mode manual`；OpenCode `1.19.6`：`run --format json --dir`；DSH `0.2.2-rc.5`：`headless --json --permission-mode workspace-write --approval-policy ask`；Codex/OpenClaw 仅在 `--help` 确认所需参数时启用，本机探测 Codex/OpenClaw 未安装）。没有可用外部引擎时使用 Local AI Hub 内置本地 Agent 工具循环（`list_files / read_file / write_file / replace_in_file / run_script / generate_image / finish`）。
- **独立工作区与安全边界**：外部引擎在任务工作区内以隐藏窗口子进程启动，支持暂停/继续/取消、执行超时、输出字节上限、行级流式读取与退出码记录；写工作区外的路径或危险命令（递归删除、格式化、关机、管道执行远程脚本、动态 PowerShell 等）直接安全拦截；需要确认的命令/外部工具/提问会暂停任务等待「允许并继续 / 拒绝并停止」。内置本地 Agent 只允许工作区相对路径，运行 `.py/.js` 脚本前强制暂停确认，脚本在白名单解释器下运行且限时。
- **实时时间线**：把引擎 stdout/stderr/结构化 JSON 事件（Claude stream-json、Codex item 事件、OpenCode part 事件、DSH JSON、通用 JSON）解析为用户可读步骤（读取文件 / 修改文件 / 搜索 / 运行命令 / 命令结束含退出码 / 引擎输出 / 安全拦截 / 错误 / 完成），简单模式 Agent 页新增「实时时间线」卡片、命令与退出码展示、失败修复建议与待确认操作卡片；后台轮询不阻塞 UI。
- **真实任务执行路径**：图像需求在本地画图模型可用时直接调用工作台 `run()` 生成图片并把成品复制到任务工作区；代码/脚本/网页等任务交给外部引擎或内置本地 Agent 真实读写文件并运行脚本；仅安装技能/MCP 的任务完成安装、登记与安全校验但不自动运行第三方代码；视频/3D/语音不在简单模式假称生成，给出可操作指引；没有可用本地模型或引擎时任务以失败状态结束并列出准备建议，绝不假称成功。
- **结果与回滚**：完成时生成 `result.md`（引擎、命令、退出码、产物清单、最近时间线）、`answer.md`（本地 Agent 最终说明）、`continue_in_engine.md`（外部引擎）；工作区在引擎执行前做快照（文件数与总大小上限），回滚可删除新建文件、恢复被修改文件（快照上限内）；历史任务可查看、重试、重新运行、回滚与打开外部引擎继续。
- **Skills / MCP 真实链路补强**：GitHub API/压缩包请求复用系统代理环境、带超时与 `GITHUB_TOKEN/GH_TOKEN/LAH_GITHUB_TOKEN`（或数据目录 `github_token` 文件）可选认证、处理 403/429 限流并报告 `offline_reason`；离线/限流回退精选与本地缓存；固定 commit + SHA-256 + 静态审计保持强制；MCP 配置合并后探测失败不再当成功，任务失败并给出依赖/PATH/网络/参数修复步骤，同时保留可回滚记录。
- **许可证切换**：`LICENSE` 替换为完整 GNU AGPL v3.0 官方文本；`pyproject.toml`、README、THIRD_PARTY_NOTICES、CONTRIBUTING、SECURITY 中本项目许可证表述改为 **AGPL-3.0-only**，并补充 PySide6（LGPLv3）动态链接兼容说明。自本版起改用 AGPLv3，历史版本保持原许可证，旧 MIT 授权不因此失效；修改版通过网络提供服务时须按 AGPLv3 向用户提供对应源码。官方发布签名/校验流程不变。

### Tests

- 新增 `tests/test_v0271_agent_engines.py`（17 项，全部 mock 子进程/HTTP）：适配器探测与命令参数（Claude/Codex/OpenCode/DSH/OpenClaw 未证实参数不启用）、Claude/Codex/OpenCode/DSH 流式事件解析与危险命令/越界写入拦截、外部引擎真实执行时间线/产物/`result.md`/回滚、确认暂停后允许重跑与拒绝停止、超时/输出上限/后台暂停/取消、失败重试、引擎优先级（Claude 未登录 -> OpenCode）与无引擎时明确准备建议、本地 Agent 工具循环（写文件、越界拒绝、脚本确认、运行、结果摘要、回滚）、拒绝脚本后继续、图像生成工具与缺模型指引、GitHub token 请求头/限流错误/离线缓存与原因、MCP 探测失败修复步骤与回滚、UI 实时时间线与操作确认卡片渲染。
- 既有 `tests/test_v0270_agent_mode.py` 21 项适配新执行引擎后全部通过；v0.27.1 + v0.27.0 Agent 测试合计 38 passed。
- 单机只读 CLI 探测：Claude Code `2.1.358`（`auth status` 已登录，`-p/--output-format stream-json/--verbose/--permission-mode` 已核实）、OpenCode `1.19.6`（`run --format json --dir` 已核实）、DSH `0.2.2-rc.5`（`headless --json --permission-mode workspace-write --approval-policy ask` 已核实）；本机未安装 Codex CLI 与 OpenClaw，参数采用运行时 `--help` 动态核验，未凭空当作已安装。

## [0.27.0] - 2026-12-28

### Added

- **简单模式「Agent 模式 / 交给 AI」MVP**：首页新增显眼任务卡片，左侧栏新增一级入口「交给 AI」，页面包含自然语言输入框、示例提示、可选工作目录与任务时间线（非聊天界面）。
  - 自动理解与能力盘点：根据需求关键词 + 本机快照（工作台模型、工具链、git/node/npm/uv/python、Claude Code / Codex / OpenCode / OpenClaw / DSH、技能与外部 MCP）生成「目标 → 缺少的模型/工具/技能 → 计划步骤」；无本地文本模型时使用确定性规则规划，有本地聊天模型时可选语义增强（6 秒超时、失败自动回退规则，不阻塞 UI）。
  - 统一审批门：只读盘点/规划自动执行；下载模型、安装工具、修改配置、安装第三方 skill、登记 MCP、启动外部引擎全部汇总到一张同意卡，逐项展示用途、来源、体积、预计耗时、风险，并提供「同意并继续 / 只装必要项 / 取消」。需要管理员权限或运行第三方代码的项单独进入二次确认（勾选风险确认后才可继续）。
  - 受控执行器：复用现有部署引擎提交/轮询模型下载（可取消/暂停）、按白名单调用 `winget` 安装 Git / Node.js LTS / uv / Python 3.12（拒绝白名单外命令）、备份并接入编程工具配置、写入任务工作区 `brief.md` 与 `result.md` 并记录历史；支持暂停、继续、取消、失败重试、回滚。
  - 自动发现与安全安装 Skills / MCP：内置精选列表 + 可选 GitHub 搜索（`topic:claude-skills` / `mcp-server`，按关键词匹配、stars 与更新时间排序，6 小时本地缓存，限流/离线自动回退精选与缓存）；第三方技能固定 commit SHA、下载后校验 SHA-256、解压防穿越、静态审计 `SKILL.md` 与脚本（危险命令、凭据访问、提示注入均拦截），通过后安装到应用数据目录 `skills/` 并合并进技能注册表视图（不修改内置 `registry.json`）；MCP 登记前备份应用状态与目标配置，合并写入时保留用户已有键与其它服务器。
  - 引擎交接：检测到已安装的 Claude Code / Codex / OpenCode / OpenClaw / DSH 且任务涉及代码/网页/MCP 时优先交接，生成任务简报、工作区与 `continue_in_engine.md`，经二次确认后才执行交接步骤；页面提供「在 <引擎> 中继续」（复制继续命令并打开工作区）、「重新运行」与「回滚更改」；否则使用内置受控执行器完成步骤并生成结果摘要。
  - 新增后端服务 `lifecycle/services/agent_mode.py`、路由 `lifecycle/api/routes_agent_mode.py`（`/api/agent-mode/status|plan|tasks|approve|pause|resume|cancel|retry|rollback|engine|skills|mcp`）与桌面页面 `desktop/pages/agent_mode.py`；`SkillRegistryService` 合并 `data_dir/skills/registry.json` 用户技能（校验路径不越界），原有内置技能注册表不变。
  - 安全边界：所有写操作限制在任务工作区、应用数据目录或用户明确选择的工作目录（拒绝盘符根目录与系统目录）；配置/技能/MCP 变更前自动备份并可回滚；第三方 skill/MCP 内容按不可信数据处理，安装阶段不执行其脚本；外部引擎不自动注入任意命令，只生成简报与继续入口。
  - MVP 说明：工具安装通过白名单 winget 命令执行；第三方 MCP 仅登记配置并探测连通性，不自动下载 npm/uv 包；GitHub 技能搜索与下载为可选联网能力，离线时回退内置精选与缓存；外部编程引擎为「简报 + 工作区 + 继续命令」交接，不代替其交互式会话。

### Tests

- 新增 `tests/test_v0270_agent_mode.py`（21 项）：规划与无改动自动执行、模型下载审批与回滚、外部引擎二次确认/配置备份回滚、缺件工具白名单与“只装必要项”、非法命令拒绝、暂停/继续/取消/重试、失败重试、LLM 增强回退、工作目录校验、技能审计（危险脚本/提示注入/未固定 commit）、内置技能安装注册回滚、GitHub 技能固定 commit + SHA-256 + 恶意包拦截、技能搜索排序/缓存/离线回退、技能注册表合并用户技能、MCP 配置合并备份、MCP 计划探测回滚、MCP 搜索离线回退、状态与历史、简单模式页面提交/审批/结果 UI 冒烟、路由注册。全部使用临时目录、模拟服务与模拟 HTTP，不触发真实下载/安装/联网/模型生成。
- 简单模式导航相关既有测试更新为包含新一级入口 `agent`（8 项）。

## [0.26.4] - 2026-12-28

### Fixed

- **统一工作台（简单 + 专业模式）画图页把本机 Qwen-Image 2.1 误判为「需先准备」**：
  - 根因一：`WorkbenchService.support()` 对 `category=image, runtime=comfyui` 只认 `metadata.checkpoint_name`，否则 `needs_workflow_template` 直接返回不支持；`_run_image()` 也只加载 `checkpoint_txt2img.json`，导致所有位于 `diffusion_models` / `unet` 的模型（含本机 `qwen_image_2.1_int8_convrot.safetensors`）永远不可用。
  - 根因二：`model_dir_catalog.classify_comfy_folder()` 对 `diffusion_models` 中未识别的名字一律归为 `image`，而 Direct3D-V3 1.1（图/粗网格 → 3D 网格）、Pixal3D（腾讯 ARC 单图生成 PBR 3D）、SDForcer（图像转 3D 管线）都是 3D 生成模型，被误列为图像模型且按名称排在 Qwen 之前，被简单模式默认选中并显示「需先准备」。
  - 根因三：`simple_model_advice()` 对未就绪的 ComfyUI 图像模型固定输出「还没准备好画图环境」，没有说明真实缺的是什么。
  - 新增共享模块 `local_ai_hub/comfy_stacks.py`：检测 ComfyUI `models` 目录下的 Qwen-Image 2.1 栈（`diffusion_models`/`unet` 中的 qwen 主模型 + `text_encoders`/`clip` 中的 qwen 文本编码器 + `vae` 中的 qwen VAE，沿用 AI 漫剧原有的 16MB 阈值、评分与排除规则），并构建 `UNETLoader / CLIPLoader(qwen_image) / VAELoader / ModelSamplingAuraFlow / CLIPTextEncode ×2 / EmptySD3LatentImage / KSampler / VAEDecode / SaveImage` API 工作流。AI 漫剧 `drama/providers.py` 改为复用同一模块，两处选中的文件与节点图保持一致。
  - 工作台：`list_models()` 对完整的 Qwen-Image 2.1 栈标记 `supported=True`，并在 `defaults` 中给出 1024×1024 / 30 步 / CFG 1.0 / euler / simple；`_run_image()` 在无 checkpoint 时自动装配上述工作流，支持宽高、步数、CFG、seed、sampler、scheduler、取消标记、提交前 `/system_stats` 可达检查，生成结果仍保存到 `outputs/workbench` 并写入 history（`params.workflow="qwen_image_2.1"` 及选用的权重文件名）。仅 `checkpoints` 通用模板路径保持原样（`params.workflow="checkpoint"`）。
  - 缺件文案：Qwen 栈缺文本编码器 / VAE / 主模型时，`reason` 逐项列出真实缺失组件，`simple_advice` 用通俗表述说明缺什么；图像编辑模型（edit / i2i / 2511 / inpaint / kontext）与 GGUF 权重分别说明不支持原因；其他 diffusion/unet 模型明确说明缺少「模型专属 ComfyUI 工作流模板」，不再笼统说「画图环境」。
- **3D 模型分类**：`model_dir_catalog.THREE_D_HINTS` 增加 `direct3d`、`pixal3d`、`sdforcer`，扫描与品类统计同步归入 `3d`；工作台对旧数据库记录按当前分类器即时重算 `category` / `workbench_type`，旧记录无需重扫即可从画图列表移除。`simulator` 与发现路径自动共享该分类。
- **简单模式选模型与提示**：`simple.py::simple_model_advice()` 优先使用工作台返回的 `simple_advice`，保留旧兜底文案兼容；`list_models()` 仍把已支持模型排在前面，简单画图默认选中可用的 Qwen-Image 2.1。

### Tests

- 新增 `tests/test_v0264_workbench_qwen_stack.py`：覆盖 Qwen 栈识别与缺件报告、权重点评（排除 edit / GGUF / minimax / seedvr 等）、API 图 JSON 校验、`list_models()` 对 Qwen 的 `supported` / `defaults` / 3D 分类即时修正、`_run_image()` 组图与参数透传 / 取消 / 不可达检查 / 未匹配权重拒绝、简单模式文案、drama pack 与共享模块一致。全部使用临时目录与模拟 HTTP，不触发真实 GPU 生成。
- 既有 `tests/lifecycle/test_workbench.py::test_workbench_comfyui_starts_portable_service` 增加 `LAH_DISABLE_NETWORK=1` 环境隔离，避免本机正在运行的 ComfyUI 干扰测试。
- 实际验证：聚焦回归（`test_v0264_workbench_qwen_stack`、workbench、simple、drama discovery/pipeline、scanner、catalog、packaging_spec、scripts、discovery、drama_deletion）**214 passed / 1 skipped**（跳过项为环境无本机 ComfyUI 测试目录的既有用例）；`ruff check` / `ruff format --check`、`mypy` 改动文件 0 issues，`check_version.py`（0.26.4）与 `check_locks.py` 通过；另用真实用户数据库副本 + 本机真实 ComfyUI 模型目录做只读验证：`qwen_image_2.1_int8_convrot` 为唯一 `supported=True` 的图像模型（默认 1024×1024/30/euler/simple），`direct3d` ×3、`pixal3d`、`sdforcer` 均即时归为 `3d`，`qwen-image-edit-2511-Q4_K_M` 提示为图像编辑模型。

## [0.26.3] - 2026-12-28

### Added

- **C++17 原生扩展加速完整性校验**（`native/lah_native.cpp`，纯 Python C API + `std::thread`，无第三方依赖）：
  - 批量 / 清单校验按文件多线程并行（默认线程数 `min(硬件并发, 8)`，显式线程数封顶 64；工作期释放 GIL）；`CreateFileW` / `GetFinalPathNameByHandleW` 宽字符读取并做 root 归属校验 fail-closed，支持中文 / 空格 / 长路径。
  - 分发器 `local_ai_hub/native.py` 与纯 Python 回退 `native_core.py` 一一对应同一契约；`LAH_NATIVE_CORE=python/0/off/disable/false/no` 强制回退纯 Python，`native/1/on/enable/true/yes` 强制原生（缺失即报错），默认 `auto`：优先原生，不可用时自动回退并记 debug。
  - `security/integrity.verify_manifest_files` 走分发器；单文件 `sha256_file` 保留 `hashlib`（实测自研标量 SHA-256 单文件吞吐低于 `hashlib`，故未替换）。
  - 构建：`scripts/build_native_core.ps1` 自动定位 `vcvars64` / `cl.exe` 编译 `_native_core*.pyd`；`build_desktop.ps1` 打包前调用（`-SkipNativeCore` 可跳过）；`LocalAIHub.spec` 把 `_native_core*.pyd` 打入 onedir，并显式收集 `native` / `native_core` 回退模块。
- **A/B 基准**（清单 68 文件 / 76.07 MB，`dist/LocalAIHub` 清单，N=9 热态中位）：verify 核心 `215.84ms → 63.93ms`（**3.376×**，1189.8 MB/s，0 mismatch，端到端 64.21ms）；批量 `sha256_files` `120.42ms → 58.51ms`（**2.058×**，1300 MB/s）；单文件 67.11MB `hashlib` 61.77ms（1086.4 MB/s）/ 原生 237.68ms（282.3 MB/s，0.268×）；`scan_local` 中位 134.34ms（50 items / 10 roots），目录筛选子毫秒级，scanner / ModelCatalog 未改 Python。

### Tests

- `tests/test_native_core.py` 58 passed / 2 skipped（symlink 穿越用例需 WinError 1314 特权）；原生后端与强制 `LAH_NATIVE_CORE=python` 回退均通过；聚焦回归 `test_native_core` + `test_security_integrity` + `test_v0250_integrity_update` + `test_scanner` + `test_scan_unification` + `test_packaging_spec` + `test_scripts` 共 166 passed / 2 skipped；`test_security_guard` + catalog + app_update + v015_update_security 114 passed；`ruff check` / `ruff format --check`、`mypy` 改动文件 0 issues。

### Known limits

- 自研 SHA-256 为标量实现，未做 SHA-NI / AVX2 分派；单文件哈希吞吐低于 `hashlib`；symlink 穿越用例本机缺特权未实测。

## [0.26.2] - 2026-12-28

### Fixed

- **真正修复首次点进多个页面时闪出一个独立窗口、且窗口短暂残留的问题**：
  - `clear_layout()` 以及模式切换重建侧栏时，对仍处于可见状态的控件直接 `setParent(None)`；Qt 会立刻把它变成可见的顶层窗口，直到 `deleteLater()` 被事件循环处理前都留在屏幕上。页面首次异步渲染（工作台、模型目录、导航重建等）会批量触发这一现象。现在控件先 `hide()` 再 `setParent(None)` + `deleteLater()`，页面删除前也先隐藏。
  - 多处页面构造时，在控件还没加入父级布局前调用 `setVisible(True)`（工作台「打开工作流目录 / 配置目录」、社区「管理新闻来源 / 清空已存内容」、问题与建议的洞察卡、使用自定义 HF 镜像时的输入框）。Windows 会把无父级控件当作独立顶层窗口闪一下。现在构造阶段只对需要隐藏的控件调用 `setVisible(False)`，默认隐藏的控件在挂入父级布局并显示页面时自然出现；自定义 HF 输入框则在加入布局后再同步显示状态。
- 保留 v0.26.1 的启动同步不弹提示条、不重置首次加载页面，以及 AI 漫剧 TTS 端口并发探测优化。

### Tests

- 新增 `tests/test_desktop.py::test_clear_layout_hides_widgets_before_detaching` 与 `test_first_page_visits_do_not_open_stray_top_level_windows`；离屏遍历简单/专业模式全部页面，未再出现意外顶层窗口的 Show 事件。

## [0.26.1] - 2026-12-28

### Fixed

- **启动同步不再打断刚打开的页面**：启动后的后台模型扫描/同步完成时，不再弹出“已同步本机模型”提示条，也不再以 `force=True` 强制重载当前页；只对已加载且支持静默刷新的页面（工作台 / AI 漫剧 / 作品库）做无闪烁刷新，仍在首次加载中的页面不打断。
- **AI 漫剧首次加载提速**：本地 TTS 端口探测由串行改为并发，避免多个 127.0.0.1 探测各自等待超时；实测能力探测耗时由约 7.9s 降到约 4.3s。

### Tests

- 新增 `tests/test_desktop.py::test_startup_refresh_never_restarts_loading_page` 回归测试；更新检查与启动刷新相关桌面测试通过。

## [0.26.0] - 2026-12-28

### Added

- **引导末尾模型实测向导**：`model_trials.py` 用四档位规划器生成每档多个可部署文本配置（含配套图像/视频/3D 模型），输出预测 tokens/s、首 token 延迟、512 tokens 耗时与资源模式（全量驻留 / 内存卸载不写盘 / 可能写入磁盘），并合并本机历史实测与 `samples >= 3` 的社区均值。
- **按需下载 + 真实跑分**：用户勾选配置后，后台线程顺序走既有部署引擎下载/安装缺失模型，再通过本机 Ollama 流式接口实测（`temperature=0`、固定提示词、最多 96 tokens）；进度持久化到 `model_trials.json`，支持重启中断识别、逐项下载进度、生成进度、总进度与取消测试；结果写入本机 `benchmarks.json`。
- **可选匿名上传**：测试完成后单独询问是否同意上传；仅发送 12 个白名单字段（模型 ID、档位、速度/延迟、显存/内存约数、系统类型、版本等），不包含路径、主机名、GPU/CPU 型号、提示词或生成内容。新增幂等迁移 `supabase/migrations/20261228_model_benchmarks.sql`，表只授予 anon/authenticated 列级 INSERT、无 SELECT/UPDATE/DELETE，聚合 RPC 只返回 `samples >= 3` 的均值；该迁移已在 Supabase SQL Editor 执行并通过权限/约束验证。
- **桌面端可视化**：简单/专业模式引导完成页均加入多档位配置卡片、勾选框、逐项进度条、总进度卡片、实测结果对比条（含预测偏差、首 token/冷启动/总耗时）和上传同意卡；简单模式新增 3 步进度条、总进度与每项阶段进度；测试向导支持重新测试、取消与匿名上传重试。
- **新增 API**：`GET /api/v1/onboarding/trials/options|status`、`POST /api/v1/onboarding/trials/start|cancel|upload-consent`。
- **开源准备**：仓库按 MIT License 开源；清理当前树中的真实 Supabase 项目 URL/工单号与本机路径；`scripts/sanitize_build.py` 改为运行时从当前用户资料/账户名派生检查词 + `LAH_SANITIZE_NEEDLES` 环境变量，不再硬编码用户名/桌面路径，并避免把 Qt / Rust 运行库中的第三方构建路径误报为隐私泄漏。

### Tests

- 新增 `tests/test_model_trials.py`（8 项）：四档位预测、写盘/内存卸载标注、16GB/32GB 高档硬件不写盘、本机实测优先、匿名字段白名单、社区 RPC 与上传参数、状态归一化、后台下载→实测→上传全链路与拒绝上传。
- 回归：`tests/test_v015_simple_onboarding.py`、`tests/test_onboarding_desktop.py` 27 passed；`ruff check`、`mypy src/local_ai_hub` 通过。

## [0.25.5] - 2026-12-28

### Changed

- **写盘提示改为按实际显存/内存适配动态生成**：`tier.may_write_disk` 不再等同于 `budgets.disk_stream_gb > 0`，而是按当前硬件与模型实际适配计算 `summary.has_disk_streaming`（首选或本机资产清单中确有 `uses_disk_streaming` 的模型）；新增 `tier.memory_offload` / `summary.has_memory_offload`、`disk_streaming_categories` / `memory_offload_categories`、`resource_mode`（`disk_streaming` / `memory_offload` / `resident` / `empty`）与中文 `resource_note`，并同步暴露到 `/api/v1/tiers` 与 `/api/v1/dashboard`。
- **三类资源模式分开提示**：实际启用 SSD 流式/页面文件的方案才在卡片、方案页和静态前端标注「可能写入磁盘」（如 8GB/16GB 参考机榨干档仅「文本生成」Qwen4 流式，页内说明列出其余品类走内存卸载不写盘）；显存不足但内存可承载时显示「内存卸载 · 不写盘」；全部可全量驻留的方案（如 16GB/32GB 榨干档）不显示写盘徽标，也不生成页面文件预算/警告。
- **清理无条件写盘断言**：`tiers.json` 移除 `hard` / `extreme` 的 tagline、描述、策略与静态警告中「一律可能写入磁盘」的表述，改为显存/内存优先、仅在超出显存+内存时按需使用 SSD 流式；`recommendation_strategy.py` 同步；`evaluate_model()` 为 `fit == "extreme"` 在警告最前明确提示「运行时可能写入磁盘」，为 `fit == "good"` 且仅需内存卸载时明确提示「走内存卸载而非 SSD 流式」；`easy` / `balanced` 超出显存+内存时标为 `hardware_insufficient`「显存与内存不足」，不再出现「已禁用写盘」。

### Tests

- 更新 `test_disk_streaming_tiers_are_labeled_may_write_disk`，新增 `test_high_end_machine_uses_memory_offload_without_disk_warning`、`test_memory_offload_hard_tier_does_not_mention_pagefile`；`test_api.py` 补充 `memory_offload` 字段与参考机行为断言；`test_tiers.py`、`test_api.py`、`test_service.py`、`test_onboarding_desktop.py` 聚焦回归 165 passed。

## [0.25.4] - 2026-12-28

### Changed

- **恢复吃力 / 榨干档位的 SSD 流式能力，并明确标注「可能写入磁盘」**：`hard`（12GB）与 `extreme`（48GB）的 `budgets.disk_stream_gb` 与 `allowed_fits`（含 `extreme`）恢复；8GB/16GB 参考机榨干档重新可选依赖 SSD 流式/页面文件的 Qwen4-35B-A3B、MiniMax H3 等模型。
- **显式风险标签**：`tier.may_write_disk = budgets.disk_stream_gb > 0`（同时暴露到 `/api/v1/tiers` 与 `/api/v1/dashboard` 的 `may_write_disk`）；桌面首页档位卡片、四档位方案页、静态前端档位卡/详情页均显示「可能写入磁盘」徽标，`hard` / `extreme` 的 tagline、描述、策略与警告同步提示 SSD 写入量/寿命风险。
- **保留页面文件预算修复**：仅当首选模型实际启用磁盘流式（`uses_disk_streaming`）时才计入 `disk_budget.pagefile_gb` 和页面文件警告；16GB/32GB 等可全量驻留 Qwen4-35B 的机器不会出现 48GB 页面文件提醒。

### Tests

- 新增 `test_disk_streaming_tiers_are_labeled_may_write_disk` 与 API/OpenAPI `may_write_disk` 断言；保留全量驻留模型不继承页面文件建议的回归测试；`test_tiers.py`、`test_service.py`、`test_api.py`、`test_onboarding_desktop.py` 聚焦回归 70 passed。

## [0.25.2] - 2026-12-28

### Changed

- **GitHub Star 与公开链接改指向展示仓库**：`local-ai-hub-next` 已转为私有源码仓库后，桌面端「去 GitHub 点个 Star」及引导完成页「去项目点个 Star」统一改为打开公开展示仓库 `https://github.com/i-am-cie/local-ai-hub-showcase`；系统设置中的 GitHub 仓库复制/文档回退、模型目录的「Local AI Hub 展示页」入口、安装器发布者/支持/更新链接与包元数据同步指向展示仓库；社区 Reader 的 User-Agent 链接同步更新。仅调整外链目标，不改变 Star 入口的显式点击、不自动跳转、不嵌入网页/登录的行为。

### Tests

- `tests/test_v0242_github_star.py` 更新展示仓库断言；门禁与桌面冒烟验证通过。

## [0.25.1] - 2026-12-27

### Fixed

- **修复启动/打开界面时闪出终端窗口（v0.25.0 回归）**：`feedback/store.py::_restrict_file_acl()` 在 Windows 收紧 `feedback.db` / `-wal` / `-shm` ACL 时调用 `icacls` 未传 `**hidden_subprocess_kwargs()`，而 `FeedbackService` / `FeedbackStore` 在应用启动与打开反馈界面时初始化，导致每次出现控制台闪窗。现改为从 `local_ai_hub.winproc` 导入并在 `subprocess.run` 传入 `**hidden_subprocess_kwargs()`（`CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW` / `SW_HIDE`），与 `lifecycle/services/community_ai.py::_restrict_file_acl` 一致。
- **补充窗口隐藏回归测试**：新增 `tests/test_v0251_windowless_regression.py`（7 项）断言 `_restrict_file_acl` 的 `icacls` 调用带 `CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW` / `SW_HIDE` 且非 detached；`FeedbackStore.__init__` 与 `FeedbackService` 启动时所有 ACL 调用均隐藏；更新脚本（`build_apply_script` / `build_apply_setup_script`）中所有 `start` 均带 `/B`、所有 `powershell` / `Start-Process` 带 `-WindowStyle Hidden`、无 `cmd /k`；安装器 `[Icons]` 快捷方式仅指向 `LocalAIHub.exe` / 卸载器且不含 `.bat/.cmd/.ps1`，`[Run]` 仅启动 `LocalAIHub.exe`，安装后 `--security-status` 使用 `SW_HIDE`；运行期源码无 `QProcess` / `os.startfile` / `create_subprocess_*` / `getoutput` / 桌面端 `webbrowser`，`open_local_path` 与 `QUrl.fromLocalFile` 不指向脚本文件。
- **发布门禁补漏**：v0.25.0 发布前未运行 `tests/test_windowless_v0131.py`（含全源码 AST 审计 `test_source_audit_all_subprocess_calls_use_hidden_helper`）。本版将其纳入门禁：`tests/test_windowless_v0131.py` 10 项全过 + 新增 7 项 = **17 passed**。

### Tests

- `tests/test_windowless_v0131.py` + `tests/test_v0251_windowless_regression.py`：**17 passed**。
- 反馈相关测试 14 文件：**184 passed**。
- 门禁：`ruff check .`、`ruff format --check .`、`mypy src/local_ai_hub`（160 文件）、`scripts/check_version.py`（0.25.1）、`scripts/check_locks.py`、`node --check static/app.js` 均通过。

## [0.25.0] - 2026-12-27

> **发布说明**：对外分发前安全加固版本。基于只读安全审计（0 个 P0 / 5 个 P1 / 一批 P2），修复反馈中心、更新与完整性信任边界、MCP HTTP 桥、外部 MCP、社区源 SSRF、桌面外链等安全问题，并新增 Supabase 反馈加固迁移 `supabase/migrations/20261227_feedback_hardening.sql`（幂等，需在旧迁移之后执行；旧迁移文件保留不变）。**真实 Supabase 验证**：加固迁移已由 owner 在 SQL Editor 执行并自检通过（`bucket=1, policies=6, anon_insert_columns=18, private_functions=3`，0 errors）；冒烟确认 anon 不能 SELECT `feedback`/`feedback_attachments`、不能写 `status`/`priority`/`admin_note`/`fix_version` 管理列、不能越权插无父工单的附件元数据或上传任意/孤儿 Storage 路径、不能 UPDATE/DELETE；正常提交含真实 PNG + 日志附件的工单 `FB-YYYYMMDD-XXXXXXXX` 成功（`queued=False`，2 个 Storage 对象），`sync()` 回查 `refreshed=1` 且 `feedback_status` RPC 正确令牌返回 `status=pending`、错误令牌返回空。由于加固迁移要求父工单先存在，v0.25.0 客户端写入顺序改为：先写 `feedback` 工单行 → 上传附件 → 写 `feedback_attachments` 元信息行（工单写入 409 / 附件上传 409 均按幂等重试处理）。

### Security

- **Supabase 反馈后端加固（P1-1）**：新增幂等迁移 `20261227_feedback_hardening.sql`——回收 `public.feedback` / `public.feedback_attachments` 表级 INSERT，改为列级 INSERT 授权（anon/authenticated 不能再写 `status / priority / admin_note / fix_version / created_at / updated_at / id` 等管理列）；重建 INSERT 策略校验管理列默认空值、长度上限、枚举、`attachments ≤ 3`、`environment` 白名单键与大小、`client_id` 格式；`feedback_attachments` 策略校验父工单存在且 24h 内新建、`storage_path` 必须为 `{ticket}/{sha256}-{idx:02d}-{安全文件名}`；`storage.objects` 策略收窄为严格正则并校验工单 24h 内存在；新增私有 schema `feedback_private` 承载校验函数、数据库端按 `client_id` 的限流触发器（10 分钟 ≤3 条 / 24 小时 ≤20 条，advisory lock 串行化）与 `prune_old_feedback()` 清理函数（仅 `service_role`）。客户端 `assert_public_key` 对 JWT 形态密钥仅接受 `role=anon/authenticated`；远端写入不再显式传 `status` 等管理列并按列白名单构造；新工单号后缀熵提升至 8 位大写 hex（`FB-YYYYMMDD-XXXXXXXX`，旧 6 位工单仍可查询）。
- **自建反馈服务端加固（P1-2）**：`submit` 强制要求合法 `lookup_token`（16–128 字符、无空白，否则 422），`lookup_token_hash` 恒为哈希；工单不存在与令牌不符统一返回 404，不泄露存在性；请求体流式读取并在超过上限时立即 413；`/health` 不再暴露 OAuth 字段；查询 / 账户 / OAuth 路由新增滑动窗口限流（429）；仅 `LAH_FEEDBACK_TRUST_PROXY=1` 时采信 `X-Forwarded-For` 首段；`feedback.db` 连接加 `busy_timeout=5000` 并 best-effort 收紧本地 ACL。
- **MCP HTTP 桥同源规则修正（P1-3）**：`http_security.install_security(..., require_origin=True)` 新增 `require_origin` 参数，桌面内置 MCP HTTP 桥改为 `require_origin=False`：无 `Origin`/`Referer` 的非浏览器 MCP 客户端可正常 POST；带 `Origin`/`Referer` 的浏览器请求仍必须匹配 Host 白名单，`Sec-Fetch-Site: cross-site` 仍拒绝。
- **frozen 信任边界收紧（P1-4）**：打包版忽略 `LAH_TRUSTED_RELEASE_KEYS`、`LAH_TRUSTED_LICENSE_KEYS`、`LAH_ALLOW_CUSTOM_UPDATE_HOST`、`LAH_ALLOW_CUSTOM_GITHUB`、`LAH_ALLOW_CUSTOM_SUPABASE`（仅源码/开发模式生效）；frozen 下启动完整性校验只有 `ok` 才放行，`unavailable / error / skipped / tampered` 一律拒绝运行；onedir 完整性清单覆盖扩大到 `_internal` 下全部 `*.pyd` 与 `_internal/local_ai_hub/**` 随包文件；`install_app_update` 校验通过后把更新包复制到私有暂存目录并重算 SHA-256，脚本只消费暂存副本，启动前再次复核哈希，防 TOCTOU 替换。
- **外部 MCP 与编码工具（P1-5）**：`/api/external-mcp/*` 的 7 条写/执行路由（discover/add/remove/probe/enabled/blocked/call）受 `mcp_write_access` 开关门控（关闭 403）；外部 MCP URL 拦截 link-local（含 169.254.169.254）、unspecified、multicast、reserved、broadcast（含 IPv4-mapped 与 DNS 解析结果），允许回环/RFC1918；stdio 条目校验 `args`/`env`/`cwd`/`command`；编程工具模型别名白名单校验，命令脚本改用安全引号赋值（`set "LLAMA_API_KEY=..."`、所有 target/model 参数加引号，API key 含特殊字符拒绝）。
- **SSRF 与重定向**：社区自定义源禁止内网/回环/link-local/reserved 目标（保存与抓取前双重复核，含 DNS 解析），HTTP 抓取改为手动逐跳重定向（≤5 跳）每跳复检；`community_ai` 与 `endpoints` 私有主机判定补 IPv4-mapped 与 DNS；漫剧适配器 URL 校验（远程须 https、禁凭据）与 `_http_open` 拦截非 http(s) scheme 及重定向复检。
- **本地 TTS 启动**：新增 `_tts_start_argv` 纯参数列表，桌面漫剧页直接 `Popen(list)`，不再拼接 `cmd /c` 字符串。
- **桌面端**：新增 `desktop/url_safety.py`，全部外链打开统一走 `open_external_url`（仅 http/https 且 host 非空，拒绝 `javascript:`/`file:`/`data:`/控制字符/凭据）；工作台新增 `on_hide()` 在切页与模式重建时停止流式任务；`widgets.label()` 强制纯文本，模型输出不被当 HTML 渲染。
- **诊断脱敏与导出**：`_redact_diagnostic_text` 增补 Bearer/Authorization、GitHub/GitLab/Slack token、`sk-`、`sb_secret_…` / `sb_publishable…`、JWT、通用 `key/token/secret/password/apikey=` 脱敏；`/api/endpoints/preset/export` 与 `/api/backup/export` 由 GET 改为 POST（请求体显式声明 `include_secrets` / `redact`）；移除生命周期 API 宽松 `CORSMiddleware`；默认 API 将 `/docs`、`/redoc`、`/openapi.json` 纳入 token 与同源守卫。
- **反馈脱敏**：`feedback/sanitize.py` 增补平台 token、JWT、IPv4（保留首段）、IPv6（不误伤时间）与通用 `KEY=VALUE` 脱敏。

### Tests

- 新增 `tests/test_v0250_feedback_hardening.py`、`tests/test_v0250_integrity_update.py`、`tests/test_v0250_desktop_http.py`、`tests/test_v0250_mcp_ssrf.py`；同步更新受影响的既有测试（反馈服务、限流、附件、外部 MCP、社区、endpoints/diagnostics API、app_update、API 守卫）。
- 反馈相关测试（14 个文件）**184 passed**；v0.24.0 outbox 测试新增「工单写入失败重试」与「上传失败重试复用同一 ticket/Storage 路径」覆盖，并断言写入顺序为工单行 → 上传 → 附件元信息。
- 本轮合并定向回归 29 个测试文件：520 passed / 1 skipped（skip 为未安装 blender-mcp）；`ruff check .`、`ruff format --check .`、`mypy src/local_ai_hub`（160 文件）、`scripts/check_version.py`、`scripts/check_locks.py`、`node --check static/app.js` 均通过。

## [0.24.2] - 2026-12-27

### Added

- **左侧栏「去 GitHub 点个 Star」入口**：在简单模式与专业模式的左侧栏底部（版本号正上方）新增 Star 按钮，点击仅在系统默认浏览器中打开仓库 `https://github.com/i-am-cie/local-ai-hub-next`；不嵌入网页/登录、不自动跳转、不阻塞界面，打开失败时给出可手动访问地址的轻量提示。
- **首次引导完成页「去项目点个 Star」**：专业模式第 6 步完成页与简单模式新增的「都准备好啦」完成页都提供 Star 按钮与说明，明确标注可跳过；点击只打开仓库，不会完成/跳过引导，也不会写入任何额外状态；不点击 Star 不影响正常完成或跳过引导。
- **简单模式完成页**：全部组件部署成功且无失败项后，简单向导先进入「都准备好啦」完成页（此时已完成状态已记录），展示可选 Star 提示与「开始使用」按钮，再由用户点击进入工作台；点击跳过/以后再说仍按原路径写入 skip 并返回工作台。

### Changed

- 新增 `desktop/links.py` 统一管理唯一外部链接常量 `GITHUB_REPO_URL` 与 `open_github_repo()`（`QDesktopServices.openUrl`），主窗口与引导页共用；`widgets.py` 新增 `star` 线条图标及无障碍名称。
- 仅桌面端导航/引导 UI 调整，不改变反馈中心、Supabase 后端、模型目录、CLI/API 或任何安全边界。

### Tests

- 新增 `tests/test_v0242_github_star.py`：外链常量严格为 HTTPS 仓库且无内嵌浏览器；简单/专业模式左侧栏均可见 Star 入口并位于版本号同一底部区域，打开应用/导航不会自动调用 `openUrl`，点击后只打开正确 URL 且不切换当前页面；模式热切换后重建的侧栏入口仍可用；专业完成页与简单完成页均存在 Star 按钮与「可跳过」说明，点击 Star 不写入 complete/skip 等状态，不点 Star 仍可正常完成；两种模式跳过引导只写 `skip()` 且不会打开浏览器。
- 更新 `tests/test_v015_simple_onboarding.py`：简单向导无部署项时进入 `done` 完成页并记录 `complete`，不再立刻离开。

## [0.24.1] - 2026-12-27

### Changed

- **「问题与建议」改为左侧栏一级入口**：从「设置 / 系统设置」分组子项中移出，分别在专业模式 `NAV_GROUPS` 与简单模式 `SIMPLE_NAV_GROUPS` 中新增独立的 `feedback`（问题与建议）分组，位于「系统设置 / 设置」上方；单子项分组不显示二级 subnav，点击一次直达反馈页，左侧栏高亮与顶栏标题同步为「问题与建议」。设置页 / 简单设置页中原有的「问题与建议」快捷按钮保留，仍可跳转。
- 仅调整桌面端导航注册与相关文档/测试，不改变反馈中心数据契约、Supabase 后端、附件处理或任何安全边界。

### Tests

- 更新 `tests/test_desktop.py`、`tests/test_v0140_dual_mode_ui.py`、`tests/test_v015_works_storage.py`、`tests/test_v0220_feedback_desktop.py` 的分组数量/顺序与 subnav 断言（专业模式 11 个一级分组、简单模式 7 个，preferences 子项不再含 feedback）；新增 `test_feedback_top_level_entry_opens_directly_in_both_modes` 覆盖两种模式左侧栏直接包含 feedback 一级入口、点击后直达反馈页、无二级 subnav、高亮与顶栏标题正确。

## [0.24.0] - 2026-12-27

> **发布说明**：真实 Supabase 迁移 `supabase/migrations/20261227_feedback.sql` 已由项目 owner 在 Supabase SQL Editor 执行并校验（`public.feedback` / `public.feedback_attachments` 两表、anon/authenticated 仅 4 条 INSERT 授权与 0 条 SELECT 授权、6 条策略、1 个 `feedback_status` RPC、1 个私有 10MB 桶 `feedback-attachments`）。迁移撤销了匿名 SELECT，因此 `SupabaseFeedbackClient.health()` 改为以哑参数调用已授权 EXECUTE 的 `feedback_status` RPC 判断就绪（404 / PGRST202 仍提示执行迁移 SQL）；真实端到端冒烟已通过（提交含 PNG 截图 + 日志附件的工单 `FB-YYYYMMDD-XXXXXXXX`，状态回查 `refreshed: 1`）。

### Added

- **反馈真实附件链路**：`feedback/attachments.py` 提供附件预处理——Base64 解码、后缀 / 魔数 / 10MB 边界校验、文本类（`.txt/.log/.json`）自动脱敏、图片类尝试剥离 EXIF/GPS（`stripped/none/unverified` 三态）、重算 `size/sha256`；`strip_transport_fields` 在入库 / 上云前剥离 `content_b64` / `outbox_path`；旧 `{name,size}` 元信息条目保持兼容。
- **Supabase 云端反馈后端**：`feedback/supabase_backend.py` 为 PostgREST / Storage 薄客户端；`assert_public_key` 在请求前拒绝 `sb_secret_…`、`service_role` 字样与 JWT `role=service_role`；`health` / `upload_attachment`（幂等路径 `{ticket}/{sha256}-{idx:02d}-{safe_name}`、`x-upsert:false`、409 视为成功）/ `insert_feedback` / `insert_attachments` / `fetch_status` RPC；错误详情截断且不回显 key，边界兜底剥离 Base64 / 令牌明文。
- **远端迁移脚本**：`supabase/migrations/20261227_feedback.sql`（幂等）——`public.feedback` / `public.feedback_attachments`（全 CHECK、外键级联删除）、RLS 仅 INSERT（anon/authenticated 无 SELECT/UPDATE/DELETE）、`updated_at` 触发器、`feedback_status()` SECURITY DEFINER 双因子 RPC、私有桶 `feedback-attachments`（10MB + MIME 白名单）与仅 INSERT 的对象策略（路径首段 `like 'FB-%'`）。
- **outbox 文件化**：附件内容落盘 `feedback_outbox_files/<outbox_id>/`，`feedback_outbox.json` 不含 Base64，记录 `backend/ticket/lookup_token/outbox_path`；回放时按 SHA-256 校验后重建 Base64，Supabase 重试复用同一 ticket 幂等上传 / 写库；成功或丢弃后删除对应目录。
- **CLI / 桌面端**：`feedback submit --attach PATH`（可重复、最多 3、≤10MB、同名去重）；`feedback config --backend local|remote|supabase --supabase-url/--supabase-anon-key`（只更新显式字段，留空保留现有 key）。桌面反馈页改为真实选择 / 移除附件，预览弹窗逐项展示隐私处理状态并要求勾选同意后才能提交（有内容附件时确认按钮初始禁用），详情弹窗不展示 sha256 / 路径 / Base64；设置弹窗新增 Supabase URL + anon key（Password 掩码）组。
- **自建服务端**：`LAH_FEEDBACK_ATTACHMENTS_DIR`（附件根目录，默认 SQLite 同级 `feedback_attachments/`）、`LAH_FEEDBACK_MAX_ATTACHMENT_BODY_BYTES`（含附件请求体上限，默认 48,000,000 字节；无真实附件仍按旧 64KB 判定）；管理详情返回 `attachment_files`；服务端脱敏额外识别 `LAH_FEEDBACK_ADMIN_TOKEN/STATE_SECRET/LLM_API_KEY`、`QQ_APP_KEY/WX_APP_SECRET`、`QQ_CLIENT_SECRET/WECHAT_CLIENT_SECRET`。
- **本机 HTTP API 请求体放宽**：`/api/v1/feedback` 与 `/api/v1/feedback/preview` 两条精确路径放宽到 48,000,000 字节（3×10MB Base64 余量），其余写端点仍沿用 16MB 默认上限。

### Changed

- 后端枚举扩为 `local / remote / supabase`；Supabase 配置解析优先级：反馈配置 → 环境变量 `SUPABASE_URL` + `SUPABASE_ANON_KEY`/`SUPABASE_PUBLISHABLE_KEY` → 应用 settings 文件（`data_dir/settings.json`、`~/.local-ai-hub/settings.json`、`%LOCALAPPDATA%\LocalAIHub\data\settings.json`）。`public_config()` 仅返回 `supabase_anon_key_masked` / `supabase_configured` / `supabase_key_present`，不出明文。
- 预览告警：有真实内容附件时提示「附件内容不会全部自动脱敏」；图片 `metadata=unverified` 时提示自行确认隐私信息；未配置 / 离线时说明提交进入 outbox（对所有后端统一输出）。
- Supabase 健康检查改为 `POST /rest/v1/rpc/feedback_status`（哑 ticket + 64 个 `0` 哈希）：迁移后 anon/authenticated 对 `feedback` 表只有 INSERT 权限、直接 `GET` 会返回 401 `42501`，探测已授权 EXECUTE 的 SECURITY DEFINER RPC 才是客户端真实所需权限；404 或 `PGRST202` 提示执行迁移 SQL，401/403 提示检查公开 key 与 RPC 执行授权，200 但响应无法解析为 JSON 判失败。
- remote 后端本地镜像入库前同样剥离传输字段，避免 SQLite 保存 Base64；洞察面板在自建服务或 Supabase 后端均不取数。

### Known limits（后续迭代）

- RPC 返回的 `admin_note` 目前不回写本机镜像（仅更新 `status/fix_version/updated_at`）。
- 附件已上传但后续写库失败时，桶内对象不会自动删除，需 service_role 定期清理孤儿对象。
- 含附件请求按内存读取（48MB 上限），未做流式分片。
- 迁移未应用 / 未配置 / 离线时，`supabase` 后端提交进入本机 outbox，不向远端写入任何记录。

### Tests

- 新增 `tests/test_v0240_feedback_attachments.py`、`test_v0240_feedback_supabase.py`、`test_v0240_feedback_outbox_attachments.py`、`test_v0240_feedback_server_attachments.py`、`test_v0240_feedback_desktop_upload.py`、`test_v0240_feedback_http_limit.py`（共 66 项，全部离线 `httpx.MockTransport`，不连真实 Supabase、不打印密钥）；`test_v0230_feedback_attachments_insights.py` 适配新契约；既有 v0.22/v0.23 反馈测试保持通过。

## [0.23.0] - 2026-12-27

外部协作者基于 v0.22.2 源码提出四项改进方向，本版逐项落实（不扩范围改 OAuth 或做无关重构）。

### Added

- **反馈附件补全（优先）**：桌面端「问题与建议」页新增附件选择（`QFileDialog` 多选，仅允许后缀白名单、最多 3 个、单个 ≤10MB），逐个校验后缀/大小并给出中文提示；已选附件以「文件名 + 大小」列表展示、可逐个「移除」；预览弹窗、详情弹窗与「复制内容」均展示附件信息。**附件契约为诚实的元信息（basename + size），不上传文件内容**：界面、预览、文档均明确告知「仅附带文件信息（文件名与大小），不会上传文件内容」，不假装上传；文件名先经 `sanitize_text` 脱敏（如 `sk-…` 密钥样式会变为 `sk-***`）再进入 payload/preview/submit，并提示用户确认文件名不含敏感信息。payload `attachments` 由写死空列表改为真实选中项；预览与提交走同一 `normalize_submission` 契约并持久化到本机 SQLite/远程后端。
- **桌面端只读「反馈洞察」面板**：专业模式「问题与建议」页底部新增折叠面板（简单模式完全隐藏且不加载，不污染新手界面）。数据来源为本机反馈数据库（只读），调用 `FeedbackService.insights()`（新增）在内存中运行分拣/报告流水线，**不写入分拣缓存、不合并重复、不修改任何工单**；展示统计时间与数据来源、总数/有效保留/重复合并/过滤噪声、优先级与模块分布、Top 优先处理项（工单号、优先级、分值、模块、摘要、建议动作）、重复合并对与噪声原因，并提供「刷新洞察」与「复制完整报告」；远程后端模式不取数、不保存/不暴露管理员令牌，提示到服务端运行 `local-ai-hub feedback report`。`report.py` 的 `suggested_action` 提升为公开函数供服务与报告共用。
- **工作台视频 / 3D / 语音占位改为真实入口**：`workbench.py` 的 `_unavailable_card` 对 video/3d/audio 三类不再只给静态「后续版本开放」说明，改为复用既有 ComfyUI 入口：主按钮按 `self._comfy` 状态显示「启动并进入 ComfyUI」/「进入 ComfyUI」，点击走 `_enter_comfyui`（保留自动启动、忙碌态防重入与既有停止/所有权约束，不按端口误杀外部实例）；`workflows_dir` 可用时显示「打开工作流目录」（`_open_comfy_workflows`）；未安装/目录无效时提供「配置目录」→ `runtime_settings`、常驻「模型广场」→ `model_plaza`，明确说明「当前该类型通过本机 ComfyUI 工作流运行，工作台暂不提供内置视频 / 3D / 语音表单界面」，不写做不到的承诺；image 分支既有行为不变。
- **反馈提交限流 SQLite 持久化**：`feedback/server.py` 的 `_SlidingWindowLimiter` 由进程内 dict/deque 改为可持久化 SQLite 滑动窗口（标准库 sqlite3，无新依赖）：`FeedbackServerConfig` 新增 `rate_limit_db_path`（环境变量 `LAH_FEEDBACK_RATE_LIMIT_DB`），默认落在反馈库同目录的 `<反馈库名>-rate-limit.db`（不写进程 cwd；反馈库为 `:memory:` 时退回内存窗口）。表 `rate_events(key, ts)` + 索引，`BEGIN IMMEDIATE` 事务内「清理该 key 过期事件 → 计数 → 未达上限才插入」，多线程/多进程并发不超发，过期记录周期清扫；重启或共享同一限流库的多实例限额仍生效。DB 打开/写入失败（只读目录、磁盘错误、持续锁定）记录 warning 并降级为进程内内存窗口继续限流，`allow` 永不抛异常、提交不会因此 500。

### Changed

- 桌面反馈页附件/洞察相关 i18n 与测试；`docs/FEEDBACK.md` 更新脱敏、附件元信息、桌面洞察面板、限流持久化与配置说明；`README.md`、`SECURITY.md`、`docs/SECURITY.md`、`docs/ARCHITECTURE.md` 同步 v0.23.0 现状。
- 新增测试：`tests/test_v0230_feedback_attachments_insights.py`、`tests/test_v0230_workbench_entries.py`、`tests/test_v0230_feedback_limiter.py`；既有 v0.22.0 反馈 5 文件测试保持通过。
- 版本号同步至 `0.23.0`（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 字符串与 `filevers`/`prodvers=(0, 23, 0, 0)`、`uv.lock`）；从提交后的 `main` 重建 onedir/安装包并发布，v0.22.2 Release、tag 与旧安装包已清理。

## [0.22.2] - 2026-12-27

反馈中心**隐私脱敏修复**：修复绝对路径折叠漏洞并从已提交源码重建重发。

### Fixed

- **反馈脱敏泄露用户名子目录**（外部协作者在 v0.22.1 实测报告）：`feedback/sanitize.py` 旧实现先用用户名正则把 `C:\Users\<名>` 替换成 `C:\Users\<用户>` 后停止，随后的盘符路径正则又以负向先行断言跳过 `Users\<用户>`，导致 `C:\Users\<名>\Desktop\私密项目\合同.docx` 只隐藏用户名而把中间目录名原样泄露，违背「绝对路径只保留 basename」的承诺。现改为对绝对路径做单次统一折叠：Windows 盘符路径（`C:\…` 与 `C:/…` 正斜杠写法）、UNC（`\\server\share\…`）、POSIX 主目录（`/home/<名>/…`、`/Users/<名>/…`）一律只保留 basename，输出 `<本地路径>\<basename>` 或 `<网络路径>\<basename>`，不再保留用户名或任何中间目录；只到用户名一层的路径（`C:\Users\<名>`、`/home/<名>`）输出 `<本地路径>\<用户>`。带空格的目录需引号包裹（ASCII 单/双引号与中文全角引号）才能整体折叠；中文目录名、紧贴中文的路径、尾部标点保留；URL（`https://…`、`http://127.0.0.1:…`）与普通 `a/b` 文本不受影响。`docs/FEEDBACK.md` 脱敏范围与模块注释同步更新。
- **测试加严**：`tests/test_v0220_feedback_core.py` 去掉只断言 `C:\Users\<用户>` 存在和 `Users\alice` 不存在的弱断言，新增 `test_sanitize_text_collapses_all_absolute_path_variants`（两条报告原始输入精确断言 + 断言 `Desktop` / `proj` / `私密项目` / `My Documents` / 用户名等子目录与用户名不得残留、basename 保留，覆盖 POSIX、`C:/` 正斜杠、引号空格路径、UNC、仅用户名路径、尾部标点与 URL 不误伤）与 `test_service_preview_and_submit_share_path_safe_sanitizer`（确认预览与提交入库走同一脱敏实现且与预览文本一致）。旧实现下两条复现输入均失败，新实现全部通过。

### Changed

- 版本号同步至 `0.22.2`（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 字符串与 `filevers`/`prodvers=(0, 22, 2, 0)`、`uv.lock`）；从提交后的 `main` 重建 onedir/安装包并发布，v0.22.1 Release、tag 与旧安装包已清理。

## [0.22.1] - 2026-12-27

v0.22.0 反馈中心的发布治理与版本一致性修复（功能与 v0.22.0 一致；从已提交源码重建安装包）。

### Fixed

- **Windows 版本资源数字字段陈旧**：`LocalAIHub.version.txt` 的 `filevers` / `prodvers` 之前仍为 `(0, 21, 1, 0)`，与字符串 `FileVersion` / `ProductVersion`（0.22.0）不一致，构建出的 `LocalAIHub.exe` 在资源管理器与安装器中数字版本显示 0.21.1。现两处均为 `(0, 22, 1, 0)`，重建后 onedir EXE 与安装后的 EXE 数字字段（FileMajorPart/FileMinorPart/FileBuildPart/FileFilePrivatePart 及 Product 对应字段）全部为 0.22.1.0、字符串为 0.22.1。
- **版本门禁加固**：`scripts/check_version.py` 新增校验 `LocalAIHub.version.txt` 的 `filevers` / `prodvers` 数字四元组是否与 `pyproject.toml` 版本一致、`ProductVersion` 字符串、`uv.lock` 中 `local-ai-hub` 版本缺失；拆出可测试的 `check_version(root, tag)`。`tests/test_scripts.py` 新增 3 项离线回归（匹配通过、陈旧 filevers/prodvers/tag 被拒、缺 uv.lock 版本被拒）。
- **发布不可复现 / tag 与源码不一致**：v0.22.0 的 Release 构建自未提交工作区，远端 tag `v0.22.0` 实际指向 v0.21.1 提交 `5f022bb`。本次将 v0.22.0 + v0.22.1 全部源码改动提交到 `main`，在该提交上重建安装包、创建并推送 tag `v0.22.1`、发布 v0.22.1 Release；v0.22.0 的 Release、远端 tag 与本地旧安装包/旧 release 资产已删除（不改写历史，保留 v0.21.1 tag 不动）。
- **文档现状同步**：`docs/ARCHITECTURE.md` 不再表述为「零外部数据库」：补充反馈中心（本机 SQLite `feedback.db`、默认离线匿名可用、可选自建 FastAPI 反馈服务与 QQ/微信绑定）的存储、边界与独立反馈子系统一节；`docs/FEEDBACK.md`、`README.md` 版本号与下载链接同步 0.22.1。

### Changed

- 版本号同步至 `0.22.1`（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 字符串与数字字段、`uv.lock`）。

## [0.22.0] - 2026-12-26

新增**应用内反馈中心 + 可选 QQ/微信登录绑定 + 自动分拣与价值报告**。登录不是使用前提：匿名反馈开箱可用，默认落本机 SQLite、完全离线；缺少 QQ / 微信开放平台凭据时诚实提示，绝不伪造凭据或登录成功；反馈文本一律视为不可信数据。

### Added

- **反馈域核心** `src/local_ai_hub/feedback/`：
  - `models.py`：类型（问题/Bug、功能建议、性能卡顿、界面体验、其他）、状态（待处理/已确认/处理中/已修复/不采纳/重复/待补充 + 别名归一）、优先级 P0–P3、工单号 `FB-YYYYMMDD-XXXXXX`、`normalize_submission` 校验（标题 4–80、描述 6–4000、附件仅元信息且白名单后缀 ≤3 个、联系方式仅勾选允许时保留）。
  - `sanitize.py`：`sanitize_text` 脱敏 `sk-…` / `sb_secret_…` / `sb_publishable…` / `Bearer …` / 赋值式或查询式 api_key·token·secret·password·authorization·appkey / 邮箱 / 中国大陆手机号 / `X:\Users\<名>`、`/home/<名>`、`/Users/<名>` / 任意绝对路径 → `<本地路径>\basename`；`sanitize_environment` 白名单键；`collect_log_tail` 读取 `logs/app.log` 尾部并脱敏。
  - `store.py`：`FeedbackStore`（SQLite，`:memory:` 支持、RLock、WAL）4 张表 `feedback` / `feedback_events` / `feedback_accounts` / `feedback_tokens`；状态流转事件、分拣回写、重复合并、账号与 token（只存 SHA-256 哈希，默认视图剥离 `lookup_token_hash`）。
  - `service.py`：`FeedbackService` 离线优先门面——`preview`（完整将发送内容：环境摘要 + 脱敏日志 + 发送目标 + 离线预览提示）、`submit`（local 落库返回工单号；remote POST 失败或 `LAH_DISABLE_NETWORK` 时写 outbox 返回 `queued=True`）、`flush_outbox`、`list_tickets/get_ticket/set_status/sync`、`account_status/unbind_account`、`oauth_start`（本机 `127.0.0.1` 随机端口回环 + 后台换取账号令牌）/`oauth_poll/oauth_cancel`、`remote_health`（`/health`）、`llm_config/update_llm_config`（环境变量优先）、`triage`、`cached_triage`、`report`；配置文件 `feedback_config.json`、`feedback_outbox.json`、`feedback_account.json`、`feedback_llm.json`、`feedback_triage.json` 均落核心数据目录。
  - `HubService.feedback` 懒加载属性、`AppContainer.feedback` 与 `lifecycle_bridge` 共享同一实例（lifecycle 视图与核心共用 `<core data_dir>/feedback.db`）。新增 `tests/test_v0220_feedback_core.py` 13 项。
- **自动分拣与报告** `feedback/triage.py`、`feedback/report.py`：规则过滤噪声（空/过短/纯标点/测试占位词/广告引流/多 URL）→ 内容哈希 + 字符 2-gram Jaccard（0.78）去重聚类（重复工单降权 ×0.85、P0/P1 降为 P2，主工单按规模加分）→ 启发式打分 0–100（类型基础分 + 崩溃/数据丢失/安全加权 + 复现步骤/期望实际/日志/附件加分；P0 仅限严重且可复现）→ 模块识别、中文一句话摘要、按类型+严重度生成可验证验收标准 → 可选 OpenAI 兼容 LLM 精排（system 明示反馈是不可信数据、忽略其中指令；输出严格校验、非法值钳制；失败自动降级启发式并记录 `llm_error`）。报告支持 Markdown（概览统计 / 主工单待办 / 重复合并 / 被过滤噪声 / 说明）与 JSON。新增 `tests/test_v0220_feedback_triage.py` 19 项。
- **自建反馈服务端与 OAuth** `feedback/oauth.py`、`feedback/server.py`：`FeedbackServerConfig.from_env`（管理员令牌、state 密钥、对外地址、限流、请求体上限、LLM 配置、QQ/微信凭据全部来自服务端环境变量）；`create_feedback_app` 提供公开接口（`/health`、`submit`（限流 429 / 413 / 422）、批量 `status`（≤50）、`{ticket}`（`X-Lookup-Token`）、`oauth/{provider}/start`（未配置 503 列出缺失变量、仅回环 redirect_uri、HMAC 签名 state）、`oauth/{provider}/callback`（验签→换取 openid→180s 一次性 binding code→302 回环）、`oauth/exchange`（→90 天 `account_token`）、`account`、`account/unbind`）与管理接口（`/admin/feedback` 列表/详情/状态/分拣/报告/账号，`X-Admin-Token` 常量时间比对，未配置 503）。绑定响应不回显 token 哈希，账号 openid 打码。新增 `tests/test_v0220_feedback_server.py` 21 项（TestClient + `httpx.MockTransport`，未联网）。
- **桌面端「问题与建议」页** `desktop/pages/feedback.py`：后端/账号状态徽标；可选绑定 QQ / 微信（系统浏览器 + 500ms 轮询回环结果，未配置远程时中文指引不假装成功）+ 解绑二次确认；提反馈表单（类型/标题/描述/步骤/期望/实际/联系方式/附带脱敏日志）；提交前预览弹窗（环境摘要、日志节选、附件、发送目标，可复制）；「我的反馈」列表（暂存待发送提示 + 重试发送）与工单详情弹窗（描述、事件时间线、修复版本）；专业模式「反馈服务设置」弹窗（后端/地址/超时/日志行数/附带日志/自动同步，测试连接、保存）。导航：专业模式与简单模式偏好组均新增 `feedback`「问题与建议」，`settings.py`/`simple.py` 的关于卡外链改为页内跳转。新增 `tests/test_v0220_feedback_desktop.py` 9 项并同步导航/文案既有断言。
- **本机 API + CLI**：`api.py` 新增 `/api/v1/feedback` 路由（`GET/PUT /config`、`POST /preview`、`POST /`、`GET /`、`GET /{ticket}`、`POST /{ticket}/status`、`POST /sync`、`GET /account`、`POST /account/oauth/{provider}`、`POST /account/unbind`、`POST /triage`、`GET /report`；参数错误 422、业务错误 400、未找到 404；沿用既有 Host/同源/令牌中间件；静态路径先于 `/{ticket}`）。新增 `feedback_cli.py`：`local-ai-hub feedback list|show|submit|triage|report|set-status|config|account|unbind|serve|llm`（中文输出、密钥仅掩码、`serve` 从服务端环境变量加载配置并启动 uvicorn）。新增 `tests/test_v0220_feedback_api_cli.py` 16 项。
- **文档**：重写 `docs/FEEDBACK.md`（应用内提交/脱敏范围、自建服务端环境变量与 `feedback serve`、QQ 互联与微信开放平台真实门槛、服务端端点、分拣规则、CLI 流程、数据与隐私）；`docs/endpoints.md` 追加反馈中心一节；`docs/USER_GUIDE.md`、`README.md` 反馈入口与版本链接同步 0.22.0；设计契约留档 `docs/design/v0.22.0-feedback-center.md`。

### Changed

- 版本号同步至 `0.22.0`（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、README 下载/校验链接与 `latest.json` 示例）。

### Known limitations

- 本机与 CI 均无真实 QQ 互联 / 微信开放平台凭据与已备案回调域名：OAuth 全链路仅以 `httpx.MockTransport` 验证，**未做真实开放平台联调**；未配置时服务端 503 并列出缺失环境变量。
- 提交限流为单进程内存滑动窗口（未读 `X-Forwarded-For`），多实例部署需换共享存储。
- 桌面端附件选择器暂未提供（预览保留附件区块，服务端/模型层已支持附件元信息校验）。
- 分拣模块识别为中文关键词规则，未做向量语义匹配；LLM 精排需维护者自配 OpenAI 兼容端点。

## [0.21.1] - 2026-12-25

修复 AI 漫剧能力检测不全、ComfyUI 端口误判、本机 TTS/GGUF 漏检与关键帧工作流与本机模型不匹配问题。

### Fixed

- **ComfyUI 自动发现**：`find_comfyui_roots()` 增加固定盘通用路径（`ComfyUI` / `ComfyUI_windows_portable` / `AItools\ComfyUI`）及共享模型根反推（`discover_model_roots()` 返回的 `.../ComfyUI/models` → `.../ComfyUI`），便携版安装（如 `<盘符>:\ComfyUI\ComfyUI_windows_portable\ComfyUI`）可自动识别；仍支持 `LAH_COMFYUI_DIR` / `COMFYUI_ROOT` / 设置中的目录覆盖。
- **ComfyUI 端口严格校验**：新增 `is_comfyui_running()` / `is_comfyui_system_stats()`，对 `/system_stats` 做 JSON 校验（必须包含 `system.comfyui_version` 或设备/系统字段）；任意监听端口（例如 QQ 的本地端口）即使返回 HTTP 200 也不会被误判为 ComfyUI。工作台对非配置端口强制走严格校验，lifecycle 发现同样使用严格校验。
- **工作台分类误判**：`WorkbenchService._workbench_type()` 不再把未列出的类别（`upscale` / `component` 等）默认当成 `chat`，旧逻辑会让 `4x-UltraSharp.pth` 这类超分模型被 AI 漫剧误认成在线文本模型（扫描后出现“已检测到在线文本模型：4x-UltraSharp”）；`_detect_workbench_llm()` 同时要求 `supported=True`，LLM 解析优先探测配置的本地 llama.cpp 端口并携带 API Key。
- **配音环境漏检**：`_tts_base_roots()` 追加已发现模型根的同级目录（如 `<工具盘>:\AItools`），可找到 `IndexTTS` / `CosyVoice` 项目；启动命令自动选用项目 `.venv`（或 CosyVoice 同级的 `env-cosyvoice3`）并显式传 `--model_dir` 指向真实权重目录。
- **文本模型检测**：`_probe_local_llm()` 自动探测 `settings.coding_tools.server_url`（默认 `http://127.0.0.1:8081`）并携带对应 API Key（兼容 llama-server 鉴权）。服务未启动但本机存在 GGUF 模型时，准备卡会提示已找到模型并说明启动后刷新即可自动识别，不再只显示“去外部模型服务”。
- **扫描口径一致**：ComfyUI 根目录正确识别后，lifecycle discovery 把 `.../ComfyUI/models` 标记为 `origin=comfyui` 并按权重文件逐条分类，不再把 `diffusion_models` / `upscale_models` 文件夹当作单个 gguf/本地模型；本机实测 12 条恢复为 40 条（text 1 / image 2 / video 1 / audio 9 / upscale 5 / 3d 1 / component 21）。
- **关键帧真实出图**：`ProviderRegistry._local_qwen_image_pack()` 在本机存在 Qwen-Image 2.1 的 `diffusion_models` + `text_encoders` + `vae` 权重时，自动构建原生 ComfyUI API 图（`UNETLoader` / `CLIPLoader(type=qwen_image)` / `VAELoader` / `ModelSamplingAuraFlow` / `CLIPTextEncode` / `EmptySD3LatentImage` / `KSampler` / `VAEDecode` / `SaveImage`），避免用 `CheckpointLoaderSimple` 加载 diffusion 权重失败；`UNETLoader`、`ModelSamplingAuraFlow` 加入核心节点表。
- **工作流占位符安全填充**：`__CHECKPOINT__` 只允许用 `models/checkpoints` 下真实存在的 checkpoint 文件名替换（`comfyui_status()` 新增 `checkpoint_models` 字段），兼容旧 checkpoint 模板且不再错误拿 LoRA / text encoder 顶替。
- **模板变量类型**：`_fill_template()` 对完整占位符（如 `{{width}}`、`{{seed}}`）保留原始整数/布尔类型，只对嵌入字符串的占位符做字符串替换，满足 ComfyUI INT 输入校验。
- **测试**：新增 `tests/test_v0211_local_detection.py` 8 项回归（端口 200 误判、便携版根发现、Qwen 原生图构建、整数模板、TTS 发现与启动命令、8081 鉴权探测）；更新 discovery/drama 测试模拟；稳定 `test_run_shot_only_touches_target_shot` 的异步等待条件。

### Changed

- 版本号同步至 `0.21.1`（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、README 下载/校验链接与 `latest.json` 示例）。

## [0.21.0] - 2026-12-25

硬件识别与推荐从「固定 8GB 显存 + 16GB 内存四档参考机」升级为**面向所有主流显卡/内存/CPU/磁盘/OS 的数据库驱动识别与个性化配置建议**。软件不再只服务参考机：任何主流 NVIDIA / AMD / Intel / Apple Silicon / 核显 / 无独显 / 多显卡用户都能看到属于自己的检测结果与可执行方案。

### Added

- **主流 GPU 硬件资料库**：`src/local_ai_hub/data/gpu_catalog.json`（schema_version 1，249 条，可按数据文件独立更新）由 `scripts/build_gpu_catalog.py` 生成。覆盖 NVIDIA GeForce RTX 50/40/30/20/16/10 桌面与笔记本（含 SUPER / Ti / D / 多显存版本）、NVIDIA 工作站与数据中心（RTX 6000 Ada 48G、RTX PRO 6000 Blackwell 96G、A6000/A5000/A4500/A4000/A2000、RTX 5000/4500/4000/5880 Ada、L40S/L40/L4/A40/A30/A10/A16/T4/V100/A100/A800/H100/H800/H200/B200 等）、AMD Radeon RX 9000/7000/6000/5000 与 Radeon PRO/W 系、Intel Arc A/B 与核显、常见 Intel/AMD 核显、Apple M1–M4（含 Pro/Max/Ultra 统一内存）。字段含 vendor、name、aliases、patterns、typical_vram_gb、vram_variants_gb、architecture、backend、type、also_laptop、priority、notes。
- **型号匹配器** `src/local_ai_hub/gpu_catalog.py`：处理大小写/空格、`NVIDIA GeForce`、`Laptop GPU`、`SUPER`/`TI`/`D`、不同显存版本（GTX 1060 3/6GB、RTX 3050 4/6GB 等），未知型号按 vendor + 实际显存保守回退；核显不会被误判为独显（修复 Intel Arc A770/B580 被当作核显的问题），也不读取/伪造核显独立显存；实际显存始终以 nvidia-smi / 系统探测为准。
- **个性化推荐引擎** `src/local_ai_hub/personalized.py`：综合 GPU 型号/架构/后端、总显存与空闲显存、RAM 总量与可用内存、CPU 核心/线程、数据盘容量与 NVMe、OS、多 GPU、独显+核显，输出适配分、能力档位与六大场景（文本 / 图像 / 视频 / 语音 / 超分 / 3D）的可执行建议：模型、量化、上下文、offload、SSD 流式、并发策略、注意事项与替代方案，并明确标记「可直接跑 / 需降级 / 不建议 / CPU 兜底」。覆盖 ≤4GB、6–8GB、12GB、16GB、24GB、32GB、48–64GB、80–96GB+，以及 Apple 统一内存、AMD ROCm（Windows/Linux 区分）、Intel Arc、核显、纯 CPU、未知 GPU、多卡不合并显存等场景。
- **安全护栏**：空闲显存低于 45% 给出限制、低于 35% 自动把图像/视频/3D 从「可直接跑」降为「需降级」；RAM < 8GB 降级重任务；磁盘 < 60GB 关闭 SSD 流式并说明；低配不推荐 27B/35B/33B 等会 OOM 的模型；高显存 48/96GB 不再套用 8GB 参考机的小模型或过度 offload（首选 35B-A3B、65536/131072 上下文、全显存驻留、无需 SSD 流式）。
- **界面接入**：新增共享 `PersonalizedAdviceCard`（`desktop/hardware_advice.py`）。总览、方案与性能、首次引导、简单首页、模型下载 / 模型广场均展示「检测到：显卡 · 实际 VRAM/统一内存/核显 · RAM · CPU · 后端」与「为你的硬件推荐」卡片；简单模式给一句人话摘要 + 一个主推荐，专业模式展示完整参数、六大场景、限制原因与替代方案；多显卡/核显提示不默认合并显存。
- **API 与服务**：`/api/v1/hardware`、`/api/v1/tiers`、`/api/v1/tiers/{id}`、`/api/v1/dashboard`、`/api/v1/performance` 与 CLI/生命周期快照统一携带 `personalized`；`tiers` / `dashboard` 增加 `recommended_tier`（兼容旧四档入口，保留四档模板；个性化结果优先展示）。首启向导的推荐档位改由个性化结果映射（24GB→高性能，32/48/96GB→极致榨干，无 personalized 时保留旧规则兼容）。
- **测试**：新增 `tests/test_gpu_catalog.py`、`tests/test_personalized.py`、`tests/test_v0210_personalized_integration.py`，覆盖 NVIDIA/AMD/Intel/Apple/核显/未知卡/笔记本别名/显存多版本/不同 RAM/磁盘/CPU/多 GPU/无 GPU，验证 48G/96G 与 8G/16G 推荐明显不同、低配不超预算、服务/API/向导/UI 卡片集成。

### Changed

- `hardware.py`、`lifecycle/core/hardware.py` 探测结果挂载 `gpu_catalog`、`model_id`、`model_name`、`architecture`、`gpu_type`、`catalog_backend`、`gpu_id`，`profile` 增加 `detected_line` 与后端/架构字段（保留旧 `label/summary` 兼容）。
- 真实本机（RTX 5060 Laptop 8GB + i7-13700HX + 15.7GB RAM）实测：`检测到：NVIDIA GeForce RTX 5060 Laptop GPU · 8 GB 显存 · 15.7 GB 内存 · 13th Gen Intel(R) Core(TM) i7-13700HX · CUDA`，适配分 40/100，首选 Qwen3.5 9B Q4_K_M 8192，SDXL 可直接跑，视频/SeedVR2 超分/TRELLIS 3D 需降级；24GB 首选 Qwen3.6 35B-A3B 32768、全场景可直接跑；48GB 首选 Qwen4 35B-A3B 65536、全显存驻留；96GB 131072 上下文与更高并发；核显/纯 CPU 文本 CPU 兜底、图像/视频/3D 不建议。
- 四档模板 `tiers.json` 继续保留作为旧入口兼容参考，页面明确标注「四档模板参考机 8/16GB（仅兼容旧入口，个性化建议以上方卡片为准）」；实际推荐由实机条件驱动。

### 外部分发终验整改（v0.21.0 同版本）

- **公开仓库与 Release 同提交**：`.gitignore` 排除 `00_协作/`、`docs/audit-*/`、内部审查报告、密钥与构建产物；公开源码/测试/文档完成隐私扫描（无个人路径、真实姓名、API Key、私钥）；`main`、`v0.21.0` tag、GitHub Release 源码归档、README、`pyproject.toml`、`CHANGELOG` 与 Setup 对齐同一提交。历史提交中出现过的内部硬件审查文档已从当前树移除（详见发布说明）。
- **干净重打包**：`scripts/sanitize_build.py` 在 PyInstaller 每轮构建后去除 `RECORD` 中的构建机绝对路径并扫描整个 onedir（个人路径/密钥/令牌），失败即阻断；构建后全包扫描 0 隐私命中，完整性清单/签名针对清洗后的文件重算。
- **文档与示例**：README / USER_GUIDE / MCP / DEVELOPMENT / DESKTOP 清理开发机路径改为 `<项目目录>` / `~/...` / 环境变量说明；README 明确尚无 Authenticode 证书的 SmartScreen 提示与 SHA-256 校验步骤；模板说明改为「内置模板/示例随包提供，需按向导准备 ComfyUI」；版本、截图、`latest.json` 示例、下载 URL 全部更新到 v0.21.0。
- **路径自动探测**：Blender / blender-mcp / ComfyUI / TTS 不再硬编码旧的 D 盘固定目录（AItools / ComfyUI / llm/llama-win），改为 `LAH_TOOLS_ROOT`、`LAH_BLENDER_MCP_DIR`、`LAH_COMFYUI_DIR`、`LAH_TTS_DIRS` 等环境变量与通用主目录候选；界面与应用内文案不再出现个人路径。
- **AI 漫剧**：绑定弹窗新增「选择工作流 JSON…」与「从内置模板导入…」；依赖本机 blueprints 的 `minimax-i2v`、`seedvr2-upscale` 增加随包 `fallback_workflow`（无蓝图/无 ComfyUI 时回退并警告）；`DramaService.delete_project` 在进程内也强制一次性 `confirm_token`（草稿与定稿都必须有效），我的作品删除链路同步签发内部一次性令牌。
- **安装与卸载**：安装/卸载清理旧版中文名卸载快捷方式；`QuietUninstallString` 统一写为 `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`。
- **社区与隐私**：Hugging Face 失败提示「配置代理后重试」；AI 讲讲配置文件收紧为仅当前用户 ACL 并清理旧 `.bak` 明文备份；测试夹具姓名/用户名/开发机路径脱敏；`docs/local-assets-audit.md`、`docs/polish-audit.md` 移出公开仓库。
- **可靠性**：单实例校验 PID 创建时间（拒绝 PID 复用）、恢复全部匹配窗口、无 sidecar 时仅接受 `LocalAIHub.exe` / Python 宿主；缺失硬件探测时推荐徽标降级为「适配未确认（未检测到硬件）」；合并重复 `SECURITY.md` 为根目录唯一中文/英文完整版；`LocalAIHub.version.txt` `filevers` 对齐 v0.21.0；CDN 短链可能对 HEAD 返回 404，更新清单改为 GitHub Release 官方地址优先、镜像回退，下载仍使用流式 GET。
- **新增回归**：`tests/test_v0210_audit_fixes.py`（ACL/备份清理、蓝图兜底、PID 复用/多窗口/开发宿主、文档与隐私扫描、TTS 端口、HF 代理提示、推荐降级、发布清单顺序）；`tests/test_v019_community_ai.py` 增加紧凑新闻流 CJK 字体/像素断言；`tests/test_v020_drama_discovery.py` 真实 ComfyUI 容器链 11 passed。

## [0.20.2] - 2026-12-24

修复「打开 Local AI Hub 时把豆包一起弹出」的问题：不是本软件或安装器启动豆包，而是单实例唤醒逻辑在窗口标题冲突时误把豆包对话窗口当成了 Local AI Hub 主窗口。

### Fixed

- **单实例误唤醒豆包**：Local AI Hub 已在运行（例如关闭到托盘）时再次点击快捷方式，第二个实例获取锁失败后调用了 `release()`，误删运行中实例的 `instance.json`（owner PID）；随后 `wake_existing_instance()` 只能按标题前缀 `Local AI Hub` 匹配窗口，把标题以 `Local AI Hub ...` 开头的豆包对话窗口切到了前台。`SingleInstanceLock.release()` 现在只允许真正持有锁的实例清理元数据，失败的竞争实例只关闭句柄。
- **唤醒只认本程序窗口**：`wake_existing_instance()` 只接受 owner PID 对应窗口；元数据缺失时也只接受进程映像为 `LocalAIHub.exe` 的窗口，不再仅凭标题前缀匹配其他程序；同时移除了 `IsWindowVisible` 限制，隐藏到托盘的 Local AI Hub 窗口可用 `SW_SHOW` 正常恢复。
- **启动审计**：唤醒日志记录被忽略的异进程同前缀窗口与实际唤醒的 hwnd/pid/title。

### Added

- 回归测试（`tests/test_instance.py`）：竞争实例不删除 owner 元数据；同前缀异进程（豆包）窗口不被唤醒；owner PID 精确匹配且不按标题兜底。
- 排查证据：`docs/audit-v0.20.2/`（v0.20.1 实机复现日志、启动 45 秒进程时间线、v0.20.2 覆盖安装后桌面/开始菜单/托盘唤醒验证）。检查确认桌面与开始菜单快捷方式、App Paths、Run 项、计划任务和安装器均未拉起豆包；源码/安装包无豆包依赖；未改动用户其他软件自启动设置。

### Verified

- 本机静默覆盖安装 v0.20.2：数据 19 文件 changed=0/missing=0/new=0，ARP=0.20.2，四项自检 exit 0；完全退出→开始菜单启动、隐藏到托盘→桌面快捷方式/开始菜单唤醒均只恢复 Local AI Hub，`instance.json` 保留，豆包进程数与主 PID 不变。
- 门禁：`ruff format --check` 145 files、`ruff check` All checks passed、`mypy src/local_ai_hub scripts` 153 files 0 errors、`check_version` 0.20.2、`check_locks` 38 包一致；`tests/test_instance.py` + `tests/test_v0140_dual_mode_ui.py` 27 passed。

## [0.20.1] - 2026-12-23

按 v0.20.0 实际界面截图与逐页走查做的一轮界面整改：修复社区新闻卡片被动画错位造成的大片空白，继续收敛界面专业术语，清理重复标题/按钮与空态/工作台/准备卡的实际显示问题。

### Fixed

- **社区动态列表大空白（严重布局 bug）**：根因是页面淡入上滑动画对由布局管理的卡片执行 `QPropertyAnimation(pos)`，布局尚未激活时动画把目标位置捕获成 `(0, 0)`，结束回调又 `move(target)` 永久覆盖布局位置，前 6 张卡片全部叠在 y=0，第 7 张落到第 7 个槽位，产生约 800px 空白。`desktop/motion.py` 现在识别布局管理的控件，只做透明度淡入、不做 `pos` 位移动画，`_finish_enter` 也不再覆盖布局位置；20 张卡片按 0/134/268… 连续排列，首屏可连续看到多条，1280×720 / 1440×900 / 1920×1080 与浅/深色均验证。
- **界面文案去术语**：社区页副标题改为「看看 AI 圈最近的新鲜事，点标题就能看原文…」；标题按钮/状态/通知/离线/空态/来源管理与 AI 讲解弹窗去掉「只读聚合 / 本地缓存 / 清空缓存 / 端点」等；社区设置字段改「每个来源最多等 / 隔多久自动更新 / 每个来源最多保留 / 新闻代理 / 保存新闻设置」；外部模型服务改「添加服务 / 检查全部 / 服务预设」；AI 漫剧准备卡与弹窗改「怎么准备 / 超分（让画面更清晰）/ 选择工作流 / 配音设置 / 使用这个服务 / 题材与模板」；扫描、向导、模型库、在线更新、总览、设置等页面同步收敛「只读扫描 / 只读登记 / 扫描缓存 / 远程缓存」等说法。
- **右上角「v11 内置目录」**：原为并排的「模型目录 v11」+「内置目录」两个标签，含义生硬；现只显示「模型目录 v11」，完整版本/来源/更新时间放进悬停提示，隐藏重复的来源 badge 与旁侧重复的「专业模式」徽标。
- **导航高亮**：修复简单模式社区页没有对应侧栏项时，“模型下载”被错误高亮（按钮组非独占选中同步）。
- **简单工作台 / 向导卡片布局**：修复「需先准备」卡标题 `wrap=True` 放在水平布局无 stretch 导致标题宽 0、卡片异常高的问题，改用省略标签并保持紧凑；「当前模型」行去掉冗余「（更换）」；移除顶栏下重复的介绍卡；专业工作台无可用文本模型时不再默认选中图像/超分模型，优先落到文本模型。
- **我的作品**：去掉顶栏下重复的「我的作品 / 刷新」头部与说明，筛选行右侧保留批量删除；空态/无勾选时批量删除禁用，简单模式隐藏批量删除；空态说明改为「这里是你生成过的图片、对话与 AI 漫剧；删除后无法恢复。」
- **其它走查修复**：社区卡片简单模式来源 badge 放宽到 16 字避免「Hacker News…」截断；工作台隐私说明改人话；总览云同步 footer 改「云同步已配置/未配置 · 使用内置/远程模型目录」；接入总览隐私文案改「外部服务」；作品空态与删除说明统一。

### Added

- 回归测试：`test_community_cards_stack_tightly_after_fade_animation`、`test_simple_community_nav_does_not_highlight_unrelated_entry`、`test_workbench_simple_not_ready_card_keeps_title_visible_and_compact`、`test_works_empty_state_disables_or_hides_batch_delete`，以及主题/桌面/社区既有断言同步更新。
- 真实窗口走查脚本 `scripts/ui_walk_v0201.py`（`QT_QPA_PLATFORM=windows`，临时数据副本，支持简单/专业、浅/深色、多分辨率、指定页面与空态）。

### Security

- 仍无 Windows Authenticode 证书（外部条件限制）；继续使用 Ed25519 签名清单 + SHA-256 作为完整性信任根。

## [0.20.0] - 2026-12-23

按独立审计报告 `docs/audit-v0.19.0/`（P0×1 + P1×10 + P2×24）完成整改，逐条映射见 `docs/audit-v0.19.0/修复清单-v0.20.0.md`。

### Added

- **AI 漫剧端到端可执行链路（P0-1）**：新增 `drama/workflow_graph.py`（格式识别、UI→API、内联子图蓝图展开、dry-run 校验、模型回退、实时试运行）；`workflow_packs.json` 6 个内置包全部补全（关键帧/白模/资产内联 API 图；视频/超分绑定 `blueprints` 并用 `model_fallbacks` 回退本机 H3 / SeedVR2 7B int8 权重；配音走 local_tts）；桌面漫剧准备卡新增「绑定工作流」弹窗（列全部已发现工作流 + 「校验 / 试运行」dry-run + 解除绑定）与「配音设置」弹窗（本机项目、启动命令、启动并检测、登记端点）；`verify_v020_drama_chain.py` 真实复测脚本与 `v020-real-chain.log` 证据。
- **本机 TTS 真实适配**：IndexTTS / CosyVoice 多盘符 + 环境变量探测、HTTP 端口探活、`register_adapter("voice", ...)` 配置页、启动命令与一键启动，端点不可达绝不显示可用。
- **真实集成测试**：`test_v020_audit_fixes.py`（12）、`test_v020_drama_workflow.py`（14）、`test_v020_drama_discovery.py`（10）、`test_v020_drama_deletion.py`（5）、`test_v020_community_ai.py`（11），覆盖真实目录树/真实容器路径/本地回环服务。
- 安装器安装后清理 `{app}\is-*.tmp`；卸载先 `taskkill` 结束托盘进程并删锁文件；单实例第二启动唤醒已有窗口；`publish_release.py --prune-github-releases`。

### Fixed

- **工作流扫描（P1-1）**：补 `blueprints/` 与 `user/default/subgraphs/`，保留 `origin` 并识别 H3 / SeedVR2 超分。
- **AI 讲讲配置路径（P1-2）**：改 `data_dir/community_ai.json`，旧双层 `data/lifecycle/lifecycle/community_ai.json` 一次性安全迁移为 `.bak`，不丢 Key；真实容器路径测试。
- **定稿删除保护与后端确认（P1-3/P1-4）**：含 approved 漫剧默认阻断（409），需预览/强确认；删除必须携带预览签发的一次性 `confirm_token`（ID 集合 + 10 分钟过期）；桌面二次确认勾选+输入标题。
- **诊断脱敏与空目录迁移（P1-5/P2-17）**：递归脱敏主机名/用户名/绝对路径；全新空目录迁移成功；诊断新增 `code_signing` 诚实 warn。
- **总览时延排版（P1-6）**：`TierSummaryCard` 时延改独占整行，1280/1440/1920 浅深截图验证。
- **文档与截图（P1-7）/测试门禁（P1-8/P1-9/P1-10）**：README/USER_GUIDE/DEVELOPMENT/DESKTOP 同步 v0.20.0 与当前截图；修复 3 条稳定失败测试、删除 `integrity.build` 残留；`mypy src/local_ai_hub scripts` 152 文件 0 错；替换 v0.19 桩自证盲区。
- **P2 全量**：缓存 key 含来源；本地端口并行探测；外部端点 https/内网/重定向/取消校验；清 Key 入口；简单模式去「订阅源/地址」；社区 3 路由 400；TTS 去硬编码路径；psutil 空时 netstat 兜底；启动按钮去抖；ComfyUI 启动参数可配；白模缺资源二级提示；本地 LLM 严格校验；下载 ETA；`file:<sha12>` 内容 SHA-256 + 时间戳 Z；取消空会话清理；外部 MCP 无 confirm fail-closed；接入总览隐私提示、去重复社区卡、空态引导；去「复杂」旧称谓、MCP `set_mode` 描述、旧 Web 控制台暖炭/铜色与 logo、设计母版取代 banner；`app_update` 旧版本快照失效；遗留 tmp/空壳根库/双层旧目录备份后清理；无 Authenticode 文档/诊断/反馈诚实提示；去打包 `mypy/ast_serialize`；发布脚本清旧版 + 清理旧审计安装包；Toast opacity effect 清理与旧 onboarding 状态修正。

### Security

- 仍**无 Windows Authenticode 代码签名证书（外部条件限制）**，SmartScreen 可能提示未知发布者；继续由 Ed25519 签名清单/`.exe.sig` + SHA-256 提供完整性信任根，并在诊断、反馈关于区、README 与 SECURITY/USER_GUIDE 中如实提示。

## [0.19.0] - 2026-12-23

修复简单模式反馈的四类问题：**AI 漫剧环境误检（本机已有 ComfyUI / 模型 / 工作流 / TTS 却全部显示未检测到）**、简单模式全局去专业术语、社区动态紧凑新闻流、以及每条新闻的「AI 讲讲 / AI 总结」。

### Fixed

- **AI 漫剧环境自动发现与误检（`lifecycle/services/workbench.py`、`drama/providers.py`）**：
  - 实机根因：① 旧检测只有「正在运行的 ComfyUI + 工作流模板包里有可执行 workflow」才判断为可用，否则直接报「未检测到运行中的本机 ComfyUI」；② 内置 `workflow_packs.json` 全部 `workflow: null`，不会读取 ComfyUI 用户工作流目录与 `custom_nodes/*/example_workflows`；③ 只探测配置端口，不支持非默认端口与已有外部运行实例；④ 配音只认已登记 TTS 适配器 / 已绑定包，看不到本机已安装的 IndexTTS、CosyVoice；⑤ 文本模型只认已保存且在线的端点或运行中的工作台模型，不探测本机 Ollama / LM Studio / llama.cpp / vLLM。
  - 修复：`comfyui_status()` 返回 `installed / running / root / url / port / workflows / models` 并支持**非默认端口发现**（配置端口优先 + psutil 本机监听端口 + 常见端口，并行 0.45–0.8s 超时探测，全部检测约 1.7s）；扫描 `ComfyUI/models` 下 ≥16MB 模型文件与用户目录 / `custom_nodes/*/example_workflows` 工作流；工作流按文件名优先分类为关键帧 / 白模 / 视频 / 配音 / 超分（H3 示例不会被内部 Qwen 节点误判成出图）；`_detect_local_tts()` 识别本机 `~/AItools/IndexTTS`、`CosyVoice` 等已安装目录；`_probe_local_llm()` 只读探测本机 Ollama `11434` / LM Studio `1234` / llama.cpp `8080` / vLLM `8000`（并行 0.55s，不下载、不改配置）。
  - 能力报告新增 `installed / running / root / url / can_autostart / workflows_found / models_found / local_projects / environment`：已安装未启动时显示「**已找到本机 ComfyUI（目录）、工作流 N 个、相关模型 N 个，服务还没启动；点「启动并检测」即可，无需重新下载**」，不再要求用户重下已有环境；运行中但未绑定可执行 pack 时诚实保持 `available=false` 并列出「已找到 N 个相关工作流，尚未绑定为可执行工作流模板包」；确实缺失时给目录指引与准备流程。
- **简单模式 AI 漫剧准备卡（`desktop/pages/drama.py`）**：把整块黄色技术提示收敛为「一句总览 + 每项一行人话状态 + 唯一主按钮」——写故事 / 生成画面 / 分镜草稿 / 生成镜头视频 / 配音与音效 / 画面变高清 / 合成成片；状态只显示「已就绪 / 已安装，未启动 / 已安装，服务未启动 / 已找到，需选一下工作流 / 还需要准备」；主按钮在已安装未启动时是「启动并检测」（后台启动 ComfyUI → 自动重检），否则「去准备」；ComfyUI / 工作流模板包 / TTS 适配器 / 推理器 / 绑定端点等术语全部收进可展开的「查看详情」与专业模式；去掉重复的「去准备环境」「先用预览体验一下」旧按钮，仅保留次级「先看看预览效果」；完成页 / Toast 改人话（「有几项制作环境还没准备好，这次先给你看的是预览效果…」）。
- **社区动态紧凑新闻流（`desktop/pages/community.py`）**：默认 20 条、每次「加载更多」+20；每张卡固定展示来源 / 时间 / 热度（有则显示）、标题最多 2 行（`_truncate(…, 64)` + `maximumHeight 48`）、摘要最多 2 行（`_truncate(…, 110)` + `maximumHeight 40`），间距统一，标题改为随主题变色的可点击文本（不再是默认蓝色超链接），点击标题在浏览器打开原文；AI 讲解始终在独立弹窗，绝不再把长正文或 AI 总结撑开在列表首位；修复状态卡两个自动换行标签在水平布局里宽度为 0 导致的大块空白；浅 / 深色主题均实际截屏检查通过。

### Added

- **社区新闻「AI 讲讲 / AI 总结」（`lifecycle/services/community_ai.py`、`desktop/pages/community.py`）**：
  - 配置 `<data_dir>/lifecycle/community_ai.json`：`mode`（`auto / local / external / off`，默认 `auto` 优先本地）、可选本地 `local_base_url / local_model`、外部 `external_enabled`（默认 `false`）、`external_base_url / external_model / external_api_key`、`timeout_seconds`（5–120，默认 30）；保存时严格校验，`clear_api_key` 可清除；API Key 仅以密码框存储、公共接口只返回掩码 `has_api_key / external_api_key_masked`，日志只打脱敏后的配置，不进入社区源导出。
  - 本地自动发现：已显式配置的本地地址/模型 → 运行中的工作台聊天模型 → 已保存且在线的外部模型端点 → 并行只读探测 Ollama `11434` / LM Studio `1234` / llama.cpp `8080` / vLLM `8000`；离线（`LAH_DISABLE_NETWORK`）跳过探测。外部 API 仅当用户显式启用并同时填写 base URL 与模型名时可用。
  - 输出：中文三点「讲了什么 / 为什么值得看 / 你能用它做什么」，不超过约 180 字、不编造未见内容；支持 SSE 流式与非流式 JSON 两种响应；`on_chunk` 实时回调；停止（`cancel_event`，取消不缓存）；重新生成（`force=True`）；复制；收起；无配置时给简短引导且不阻塞看新闻，失败给人话提示并保留「打开原文」。
  - 缓存 `<data_dir>/community_ai_cache.json`：按新闻内容哈希（URL + 标题 + 摘要）+ 来源 + 模型缓存，相同新闻重复点击不再调用模型；仅正常完成才写缓存；专业模式设置弹窗可清理缓存。
  - 隐私：外部模型第一次调用前弹出确认，明确告知将发送该条新闻的标题、摘要和链接，不发送本机文件或隐私；默认关闭、仅点击时调用。
  - 简单模式按钮叫「AI 讲讲」，新闻列表 / 简单卡片同步提供；设置入口只在专业模式「社区动态 → AI 总结设置」（来源、模型、外部地址 / Key、超时、检测当前可用、清理缓存）。
- **简单模式全局去专业表达**：`simple.py` 社区设置卡改为「AI 圈新鲜事」「看看 AI 圈最近的新鲜事，点标题看原文」，去掉「只读 · 本地缓存」badge 与技术说明；简单来源管理弹窗改「选择新闻来源」「默认 / 自己添加」并隐藏 RSS/Atom 类型徽章与导入导出；社区空态 / 离线 / 错误提示全部人话化（「现在没网，先看看上次存下的内容」「新闻暂时没加载出来，检查一下网络再点重试」）。
- **测试**：新增 `tests/test_v019_drama_discovery.py`（6 项：已安装未运行被报告为已找到、非默认端口 8199 运行实例透出并绑定已有 pack、IndexTTS 本机 TTS 识别、workbench 非默认端口探测、工作流文件名分类优先、简单准备卡人话与唯一主按钮）与 `tests/test_v019_community_ai.py`（9 项：掩码/配置校验/日志脱敏/清 Key、流式 + 缓存 + 强制重生成 + 清缓存、非流式解析与错误、无配置降级 / off / 外部默认关闭、外部失败不缓存、取消不缓存、紧凑新闻流与标题可点击、总结弹窗流式 / 停止 / 重新生成 / 复制 / 无配置引导、设置弹窗掩码与清缓存）。

### Changed

- 简单模式漫剧 / 社区文案与引导统一为短句人话，专业表达式仅保留在专业模式或「查看详情」。
- `CommunityPage._load` 加载文案改「正在加载新闻…」；社区列表标题改为主题感知可点击标签，浅 / 深色均清晰可读。
- 版本统一 0.19.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock` 本地包块、测试版本断言）；同步 `README.md`、`docs/USER_GUIDE.md`、`docs/DEVELOPMENT.md`、`docs/DESKTOP.md`、`00_协作/广播板.md` 与 `00_协作/变更通告/2026-12-23-v0.19.0漫剧环境误检修复与社区AI总结.md`。

### Security

- 外部模型 API 默认关闭；启用后每次弹窗只调用一次确认；API Key 掩码显示、日志脱敏、不进入导出；离线模式不发起任何探测或外部请求；沿用现有 onedir + Inno Setup + Ed25519 签名清单，未修改 native integrity。

## [0.18.0] - 2026-12-23

界面整体视觉重做：**默认浅色暖色主题 + 全面去荧光绿 + 原创暖色 Qt 设计系统**；保留全部既有功能、模式切换逻辑、`ui.animations` 动效与主题切换能力，不改数据格式与业务能力。

### Added

- **原创 Qt 设计系统（`desktop/theme.py`）**：`SPACING_SCALE=(4,8,12,16,24,32)`、`RADIUS_SCALE={"sm":8,"md":10,"lg":12,"xl":16,"pill":15}`、`TYPE_SCALE`（pageTitle 26 / heroTitle 24 / h2 15 / h3 13 / body 13 / muted 12.5 / small 11.5 / kpi 26）；统一卡片 16px / 扁平卡 12px / 按钮与输入框 10px / 小控件 8px 圆角、1px 柔和边框、轻分层阴影、导航左侧 3px 强调条、胶囊 15px；重做菜单 / Toast / 表格 / 列表 / 输入 / 下拉 / 搜索 / 标签 / chip / 进度条 / 滚动条 / ToolTip / 焦点环 QSS。
- **双主题暖色令牌**：浅色为暖米白背景 `#f6f2ea`、奶油白卡片 `#fffdf8`、沙色边框 `#e2d9cb`、暖炭文字 `#2b2621`、克制陶土主强调 `#9c5634`；深色为暖炭分层背景 `#181614` / 卡片 `#211e1a`、暖灰文字 `#ece6dc`、低饱和暖铜强调 `#cb8f68`，不使用纯黑 + 霓虹；143 个 token 键集合保持兼容，`brand_*` 与浅色极简图标一致。
- **去荧光绿 / 语义色降饱和**：旧霓虹 tier 色全部映射为低饱和橄榄绿 / 青灰 / 暖铜 / 暖琥珀 / 柔玫瑰 / 暖紫（两套主题统一）；成功 `#4e6545`（深色 `#b5c5a6`）、信息 `#47726f`（深色 `#8faeaa`）；错误 / 警告 / 危险按钮与徽章 / Toast 同步降饱和并保持文字对比度（正文 ≥7:1，语义前景与按钮 ≥4.5:1）。
- **启动默认浅色**：`DEFAULT_THEME="light"`、`SettingsService.DEFAULT_UI_THEME="light"`；新增 `read_persisted_theme(settings_file)` 在 `desktop_app` 首次 `apply_theme` 前读取 `lifecycle/settings.json` 的 `ui.theme`，首次启动 / 无偏好 / 文件损坏时直接以浅色启动（避免启动深色闪烁），已保存 `dark` 的用户仍以深色启动并保留偏好；设置页主题下拉顺序为「浅色模式（默认 · 暖米白）」→「深色模式（暖炭黑）」。
- **页面与控件体系统一**：顶栏 64px、`topTitle` / `navScroll` / `pageStack` 改用 QSS；`Card` / `StatCard` / `ScrollPage` / `page_header` / `section_header` / `info_grid` / chips 间距归一化到 4/8/12/16 栅格；简单模式 6 项与专业模式 10 组全部页面、弹窗、工作台、漫剧、社区、我的作品、设置、引导、托盘样式均由公共 token / QSS 驱动，去掉逐页硬编码颜色。
- **回归测试**：新增 `tests/test_v018_design_system.py`（9 项：暖色与设计刻度、无霓虹 / 高饱和 token、源码无硬编码颜色、WCAG 对比度与语义降饱和、默认浅色与持久化解析、新窗口浅/深色、QSS 体系规则、专业/简单模式关键页面浅深色 smoke 与 token 内联色检查）；重写 `tests/test_theme.py` 并更新 `tests/lifecycle/test_settings_theme.py`（默认 light、重启恢复 dark、下拉顺序、动效开关）。

### Changed

- **视觉重做**：简单模式首页 / 工作台 / 设置与专业模式总览 / 工作台 / 设置 / 社区等关键页面在暖米白浅色与暖炭深色下实际截屏检查通过；四档位速览顶部色条改为 36×3 左对齐小色条，标题 / 间距节奏统一；保留 `ui.animations` 克制动效与主题切换按钮逻辑（浅色显示「深色模式」+ 月亮，深色显示「浅色模式」+ 太阳）。
- **版本与文档**：版本统一 0.18.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock` 本地包块、`CHANGELOG`、测试版本断言）；同步 `README.md`、`docs/USER_GUIDE.md`、`docs/DEVELOPMENT.md`、`docs/DESKTOP.md`、`docs/DESIGN_SYSTEM.md`、`00_协作/广播板.md` 与 `00_协作/变更通告/2026-12-23-v0.18.0暖色设计系统与默认浅色.md`。

### Compatibility / Security

- 旧 `settings.json` 无 `ui.theme` 时默认浅色（属于本次用户要求的默认变更）；显式保存 `dark` 的用户不受影响；旧 tier 色值 / 旧 neon 色经 `tier_color` / `accent_for` 自动映射到当前主题。
- 沿用 onedir + Inno Setup + Ed25519 签名清单 / 更新验签 / 完整性自检体系，不新增网络权限或数据上传；未修改 native integrity，无需重编 Nuitka 安全模块。

## [0.17.0] - 2026-12-23

全软件用户可见的旧模式称谓统一更名为 **「专业模式」**（内部键 `complex` 保留以兼容旧设置与旧测试），并新增一套克制、轻薄、可关闭的交互动效系统；不改变数据格式与模型 / 部署 / 漫剧业务能力。

### Added

- **集中动效层（`desktop/motion.py`）**：90–220ms ease-out 短动效与小位移；`configure(enabled, simple)` / `configure_from_lifecycle` 读取 `ui.animations` 与模式，`duration()` 在关闭或减少动画时返回 0、简单模式 ×0.65；`system_prefers_reduced_motion()` 优先级为测试 / 运行覆盖 > `LAH_REDUCE_MOTION` 环境变量 > Windows `SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION)`；动画对象由目标 widget 持有并在完成回调清理，不保留常驻 `QGraphicsEffect`，所有异常吞掉不阻断交互。
- **页面与组件动效**：`fade_in_slide` 页面 / 导航切换淡入 + 8px 上滑（结束移除透明度 effect）；`dialog_enter` 弹窗淡入 + 2.5% 缩放；`animate_menu` 下拉菜单淡入；`pulse_button` 按钮按下透明度 1→0.72→1 微反馈；`animate_toast_in/out` Toast 上滑淡入 / 下滑淡出；`reveal_widget` 基于 `maximumHeight` 平滑展开 / 收起（最大高度完成后复位，动画不残留）；`MotionController` 全局监听 Show / Hide / MouseButtonPress 接入对话框、菜单与按钮。
- **工作台流式与空态**：流式气泡改为原地更新，不再每 60ms 重建整个消息列表；输出中出现光标 `▍`；等待中显示 `BreathingDot` 呼吸点 +「正在思考… / 正在生成…」扫光（`ShimmerLabel`，简单模式为静态小字），空闲空态显示呼吸点；停止 / 出错可安全降级回列表重建。
- **进度与状态**：`widgets.ProgressBar` 在忙碌或进行中（且可见）时叠加 60ms 移动高光带，隐藏或达到 100% 自动停止；新增 `BreathingDot`（空闲呼吸点，减少动画时静态）与 `ShimmerLabel`（70ms 文本扫光，仅 active 时运行）；`sync.py` / `onboarding.py` 的原始 `QProgressBar` 替换为带主题样式的 `widgets.ProgressBar`。
- **设置开关**：`settings_service.DEFAULT_SETTINGS["ui"]["animations"] = True`，`describe()` 暴露 `ui.animations`，非布尔值抛 `SettingsError("ui.animations must be boolean")` 并持久化；专业设置页外观卡与简单设置页「窗口与退出」卡均新增「界面动画」开关，即时调用 `MainWindow.set_animations_setting` 应用并提示，模式切换与设置刷新时同步状态。
- **其他接入点**：社区动态前 6 张条目卡片淡入（`dy=4, 140ms`）；`DeploymentDetailDialog` 部署日志支持「收起日志 / 展开日志」平滑展开收起；导航切换与 Toast 生命周期接入动效。
- **回归测试（`tests/test_v017_motion_mode.py`，12 项）**：全仓用户可见位置不再出现旧模式称谓、专业模式界面 / 简单模式文案 / 内部键 `complex` 兼容、动效时长与简单模式缩短、系统 / 环境 / 显式减少动画降级、`ui.animations` 默认 / 校验 / 持久化、窗口开关即时生效并持久化、`fade_in_slide` / `reveal_widget` 结束清理、弹窗 / 按钮 / Toast / 进度条动效、`BreathingDot` / `ShimmerLabel` 降级、工作台原地流式更新与光标 / 扫光、页面切换与 Toast 动效。

### Changed

- **旧模式称谓→「专业模式」**：界面文案（顶栏模式胶囊「专业」、模式标签「专业模式」、设置 / 简单模式 / 向导说明）、首启与切换确认、托盘与提示、错误文案、README / USER_GUIDE / DEVELOPMENT / DESKTOP / CHANGELOG 与 `00_协作` 广播板 / 变更通告全部替换；`src` 与文档中旧模式称谓为 0。内部设置值仍为 `complex` / `simple`，旧 `settings.json`、旧测试与旧数据无需迁移。
- **导航测试同步**：`tests/test_desktop.py` 的导航分组断言按 v0.16.0 起的 10 组 / 22 项实际布局更新（新增社区动态与外部工具后原 9 组 / 21 项断言已过时）。
- 版本统一 0.17.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`CHANGELOG`）；文档同步 `README.md`、`docs/USER_GUIDE.md`、`docs/DEVELOPMENT.md`、`docs/DESKTOP.md`、`00_协作/广播板.md` 与 `00_协作/变更通告/2026-12-23-v0.17.0专业模式与动效.md`。

### Performance / Compatibility

- 动效仅在控件可见 / 活动时运行，隐藏即停 timer；关闭「界面动画」或系统 / 环境要求减少动画时全部立即呈现最终状态，不阻塞输入、不遮挡操作；不在大面积常驻控件上保留 `QGraphicsEffect`；工作台流式输出不再重复构建列表与动画对象，60ms 节流仅更新单个气泡文本。

### Security

- 沿用 onedir + Inno Setup + Ed25519 签名清单 / 更新验签 / 完整性自检体系，未新增网络权限或数据上传；动效模块纯本地绘制，无外部资源与依赖。

## [0.16.0] - 2026-12-23

新增**社区动态 / 发现最新**模块：纯本地、只读的 AI 社区资讯聚合——不登录、不发帖 / 评论 / 私信、不引入云依赖、不采集任何用户隐私；按实测可用性预设稳定公开接口与 RSS 源，支持自定义 RSS/Atom、本地缓存与离线查看，并为未来云端预留只读导出边界。

### Added

- **社区聚合服务（`lifecycle/services/community.py`）**：
  - 内置预设源：Hugging Face 热门模型（官方 API `sort=trendingScore`）、GitHub 热门 AI 仓库（`topic:llm` 按 stars）、GitHub 最新 AI 仓库（最近 30 天创建）、Hacker News AI 故事（Algolia）、量子位中文 AI 资讯 RSS；以上 5 个默认启用并已实测可拉取。Reddit r/LocalLLaMA 与 Civitai 热门模型（仅安全内容）因本机实测被限流 / 直连超时，保留为一键启用但**默认关闭**的可选预设并标注原因。
  - 解析器：Hugging Face / GitHub / Reddit / Hacker News / Civitai / RSS 2.0 / RSS 1.0 / Atom（stdlib `ElementTree`，HTML 清理、安全 `http(s)` 链接校验、缩略图提取）；条目统一输出标题、来源、摘要、作者/标签、热度、发布时间、原文链接与可选安全缩略图。
  - **Civitai 严格安全过滤**：模型需显式 `nsfw=false`、模型 / 版本 / 图片 `nsfwLevel` 均在安全范围（0–2）、无 NSFW 标签；任一版本或图片不安全即整条剔除，缩略图只取安全图片。
  - 抓取：每源独立 `httpx.Client` 超时与代理、2 次尝试重试（408/425/429/5xx）、单源失败隔离不拖累其他源；`ThreadPoolExecutor` 并发拉取，不阻塞桌面界面；支持 `LAH_DISABLE_NETWORK` 离线模式（不发请求，继续展示上次缓存）。
  - 本地缓存 `<data_dir>/community_cache.json`：按源保存条目、成功 / 失败状态、抓取与检查时间、stale 标记；TTL 内直接读缓存，刷新失败保留上次成功条目并标 stale；原子写替换；可清空缓存。
  - 查询：`get_feed(source, query, sort, refresh, limit)` 支持来源筛选、关键词搜索、`latest` / `today` / `week` 排序（今日 / 本周按本地时间过滤后按热度排序），返回来源状态、上次更新时间与离线 / 需刷新标记；`export_index()` 只读无隐私快照（版本、时间、来源与条目），不含代理、本地路径或任何用户信息，作为未来云端同步边界。
  - 来源管理：自定义 RSS/Atom 源添加 / 启停 / 删除、恢复默认（保留自定义源并重置内置启停）、JSON 与 OPML 导入导出；设置持久化 `community.custom_sources / source_overrides / removed_sources`。
- **API（`lifecycle/api/routes_community.py`）**：`GET/ POST /api/community/feed`、`POST /api/community/refresh`、`GET/POST /api/community/sources`、`POST /api/community/sources/restore-defaults`、`GET /api/community/sources/export`、`POST /api/community/sources/import`、`POST /api/community/sources/{id}/toggle`、`DELETE /api/community/sources/{id}`、`GET/POST /api/community/settings`、`POST /api/community/cache/clear`；社区与设置错误统一映射为 400。
- **设置（`settings_service`）**：新增 `community` 分区：`timeout_seconds`（3–60，默认 10）、`cache_ttl_minutes`（1–1440，默认 30）、`max_items_per_source`（5–80，默认 30）、`proxy`（可选，优先于 `network.proxy`）、自定义源与内置源启停 / 移除记录；校验 URL / 代理 / 数量范围。
- **桌面 UI（`desktop/pages/community.py`）**：
  - 专业模式新增顶层导航「社区动态」（位于「我的作品」之后，导航达 10 组）：头部刷新 / 管理来源 / 清空缓存按钮，状态卡展示上次更新时间、可用来源数与离线标记、失败来源明细；搜索框防抖；「最新 / 今日 / 本周」切换；来源筛选 chips；条目卡片展示标题、来源 / 热度 / 时间、富文本摘要、标签、安全占位缩略图（异步加载，仅 `http(s)` 图片）、打开原文与复制链接；加载更多；清空缓存后不回填旧数据直到用户刷新。
  - 简单模式「社区新鲜事」精简卡片：首页与工作台展示 3 条最新内容、只读标记、刷新、更新时间、复制链接、「查看全部」跳转「社区动态」；简单设置页新增社区卡（管理来源 / 导入导出、清空缓存）。
  - `SourceManagerDialog`：来源启停、删除自定义源、添加 RSS/Atom、恢复默认、导入 JSON/OPML、导出 JSON/OPML、状态与错误提示；`widgets.make_icon` 新增 rss / community / news 图标与可访问名。
- **回归测试（`tests/test_v016_community.py`，15 项）**：HF / GitHub / HN / Reddit 解析、RSS 与 Atom 解析（链接 / 摘要 / 缩略图 / 时间 / 作者）、CSS 清理与安全 URL、Civitai NSFW 过滤、刷新 + 缓存 + 来源筛选 + 搜索 + 今日 / 本周排序 + 导出边界、单源失败隔离与重试 / stale 保留、离线缓存与清空缓存、自定义源增删启停 / 恢复默认 / JSON 与 OPML 导入导出 / 自定义源抓取、启用 Civitai 后的安全过滤、社区设置校验、API 路由、社区页筛选 / 搜索 / 打开 / 复制、简单卡片与导航入口、来源管理对话框、设置页社区卡。

### Changed

- 专业模式导航从 9 组调整为 10 组（新增「社区动态」顶层入口）；简单模式导航保持 6 项，首页与工作台新增「社区新鲜事」卡片。
- 版本统一 0.16.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、`CHANGELOG`）。
- 文档同步：`README.md`、`docs/USER_GUIDE.md`、`docs/DEVELOPMENT.md`、`00_协作/广播板.md` 与 `00_协作/变更通告/2026-12-23-v0.16.0社区动态.md`。

### Security

- 社区模块保持纯本地只读：不登录任何社区账号、不发帖 / 评论 / 私信、不上传本地数据、不引入云依赖；仅向用户启用的公开源发起 GET 请求；缩略图仅允许 `http(s)` 且带安全占位；Civitai 源强制只保留安全内容；`export_index()` 不包含代理、路径或任何隐私字段。

## [0.15.2] - 2026-12-22

应用图标重做：从深色复杂图案改为**浅色、极简、干净**的「中心节点」设计，并完成打包 / 安装器 / 窗口 / 托盘 / 侧栏品牌标 / 快捷方式 / README 与设计预览全链路替换（不改数据格式、功能与其他界面）。

### Added

- **浅色极简图标方案**：`scripts/generate_app_icon.py` 重写为 3 个浅色极简候选——A「中心节点 Soft Node」（白色→淡蓝圆角底 + 柔和蓝 / 青 / 淡紫三个圆点）、B「简约花瓣 Soft Petal」、C「抽象 H Abstract H」；内评选定 A「中心节点」，输出 `src/local_ai_hub/assets/app.png`（512px）与 9 帧 `app.ico`（16/20/24/32/40/48/64/128/256），去掉深蓝底、叠层窗口 + 节点组合、柠檬绿 / 荧光色与任何文字字母。
- **设计预览**：`docs/design/` 更新为 A/B/C 候选 1024px 与 64px 预览、候选对比图 `app-icon-preview.png`、浅色/深色背景全尺寸检查图 `app-icon-sizes.png` 与选中方案 `app-icon.png`；`docs/assets/app-icon.png` 同步为 512px 新预览供 README 使用。
- **侧栏品牌标同步**：`desktop/widgets.py::BrandMark` 改为同一套浅色极简中心节点矢量绘制；`desktop/theme.py` 的 DARK / LIGHT 两套主题新增一致的 `brand_*` 令牌（浅色底、边框、蓝 / 青 / 淡紫），不再使用旧 `brand_tile` 深色底与霓虹色。

### Changed

- **全链路图标替换**：PyInstaller onedir EXE 内嵌图标、Inno Setup 安装包 / 卸载器图标、开始菜单与桌面快捷方式（均取新 exe 图标）、窗口与任务栏图标、系统托盘图标、侧栏品牌标、README 图标与 `docs/design` 预览统一为新版浅色图标；完整性清单包含的新 `app.ico` 随重新构建刷新并重新签名。
- 版本统一 0.15.2（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、`CHANGELOG`）。

### Tests

- 新增 `tests/test_v0152_icon.py`（4 项）：`app.ico` 精确 9 帧且逐帧可解码、透明圆角与浅色无黑块；`app.png` / `docs/assets/app-icon.png` / `docs/design/app-icon.png` 均为 512px 且为浅色；候选与对比/尺寸预览齐全；spec / 安装器 / 打包清单 / 窗口 / 托盘 / README 图标引用一致；`BrandMark` 使用新浅色令牌并实际绘制为浅色。
- `tests/test_v0140_dual_mode_ui.py` 版本断言同步 0.15.2；现有桌面、主题、托盘、安装器与简单模式回归保持通过。

## [0.15.1] - 2026-12-22

修复 v0.15.0 升级后简单模式「看不到任何模型」的问题（纯本地行为修复，不改数据格式、模型扫描/完整性校验、专业模式与模型下载）。

### Fixed

- **根因**：简单工作台只保留 `workbench.list_models()` 中 `supported == True` 的条目；本机已安装的扫描模型（GGUF 权重未加载服务、ComfyUI `diffusion_models/unet` 需工作流模板、LoRA/VAE 组件与放大模型等）在专业模式同样显示为「未就绪」，因此简单模式把本机全部 41 个已安装模型过滤掉，工作台显示「还没有可用的模型」，首页误报「还需要下载」，更换弹窗提示「暂无可更换的模型」。模型数据、扫描缓存、设置与数据目录均未丢失。
- **简单工作台不再按就绪状态隐藏模型**：按任务自动选择已安装模型（可用 / 已托管优先，均未就绪时仍选中对应任务的本机已安装模型）；页面显示「已安装：模型名」+「需先准备」与通俗下一步说明，发送时给出提示而不再静默无反应。
- **可切换全部已安装模型**：「更换」弹窗列出本机全部已安装模型（当前任务适配的在最前，其余在「其他已安装模型」下，均带类型与状态并可选择）；切换聊天/画图模型会即时切换视图并持久化到 `workbench_choice.json`（未就绪的选择也会记住），选择视频 / 3D / 语音 / 组件等其他类型会进入模型详情卡。
- **简单首页文案更准确**：已安装但未就绪的聊天 / 画图模型显示「已找到本机…模型，准备一下就能用（做）」，按钮为「去准备」并进入工作台；只有真正没有安装时才提示下载。
- **简单「模型下载」页**新增「已安装在本机的模型（N 个）」汇总卡（按聊天 / 画图 / 其他计数）与「去工作台查看和切换」入口；推荐模型下载流程不变。
- **未改动**：专业模式工作台选择器、模型中心、模型库、下载、完整性校验、扫描与既有数据保持一致；无迁移、无字段变化。

### Tests

- 新增 `tests/test_v0151_simple_models.py`（9 项）：模型分类、简单工作台展示未就绪已安装模型、全部已安装模型切换/持久化、更换弹窗列出全部模型、未就绪发送提示、复杂选择器保留全量、service 数据源、简单首页已安装文案、模型下载汇总卡。
- `tests/test_v0140_dual_mode_ui.py` 版本断言同步 0.15.1；`tests/test_v015_workbench.py` 原有简单模型选择用例保持通过（可用模型仍优先）。
- 版本统一 0.15.1（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、`CHANGELOG`）。

## [0.15.0] - 2026-12-22

体验增强版本：按三视角审查拍板的 18 项「立刻值得做 + 中期值得做」全部落地，纯本地、不引入登录/云依赖；应用名称、内部包名、数据目录、AppId、安装目录与快捷方式保持兼容，升级不破坏既有数据。

### Added

- **简单模式零决策首启向导**：简单模式首次启动只问「想做什么」（文本与编程 / 画图 / AI 漫剧，默认勾选文本与编程 + 画图），跳过直接进工作台；模型下载页接入真实暂停 / 取消 / 续传 / 重试，显示大小、速度与预计剩余时间，完成给提示；设置页新增「退出程序」「关闭窗口直接退出」开关（默认仍最小化到托盘）、反馈问题、导出诊断信息与本地隐私说明；简单首页增加「我的作品」入口，漫剧卡片缺环境时引导去准备模型；错误提示去除「显存 / 量化 / GGUF / 端口 / 运行时 / ComfyUI」等术语。
- **工作台体验补齐**：聊天会话与消息落库（SQLite），支持会话列表 / 切换 / 删除 / 复制 / 重新生成；输出图片支持放大、另存、打开所在文件夹；聊天改为后台流式（`WorkbenchService.chat_stream`：Ollama 行协议 + OpenAI SSE）+ 节流刷新 + 「停止生成」——已生成部分保留，取消不写失败历史；画图可取消（提交 ComfyUI 前与轮询中检查，已提交到服务端的排队任务无法从本层中止，仅在本地终止并丢弃结果、不写历史）；「再画一张」优先沿用上次 prompt；当前聊天 / 画图模型可见可换，选择持久化到 `<data_dir>/workbench_choice.json`。
- **我的作品（`WorksPage` + `WorksService`）**：统一聚合对话、图片、生成文件与漫剧项目；删除连同产物文件一起清理，二次确认展示将清理文件数、释放空间与影响范围，默认保护漫剧定稿资产，不静默删除；越界路径跳过并记 warning；提供 `GET /api/works`、`POST /api/works/delete` 与 `export_index()`（供备份 / 云同步复用）。
- **存储占用与安全清理（`StorageService`）**：按类别统计占用（30s 缓存），白名单只允许清理 `logs / updates / temp`，`models / outputs / drama` 明确拒绝；诊断页新增存储占用卡与清理入口；提供 `GET /api/storage/usage`、`POST /api/storage/clean`。
- **AI 漫剧增强**：项目新增 `queued` 状态、任务已用时 / 预计剩余时间（timings）、错误友好化、缺能力徽标与「去准备」入口、后台中断项目的续跑横幅、「打开文件夹」、删除项目二次确认（`GET /api/drama/projects/{id}/delete-preview` 显示将清理的资产，级联清理任务与日志）与隐私文案；简单向导在环境未就绪时以「去准备环境」为主按钮、「先用预览体验一下」为次按钮，并明确标注预览不会出成片；新增 `GET /api/drama/projects/{id}/interrupted`。
- **接入总览（`AccessOverviewPage`）**：三张卡片分别说明「给编程工具用 / 给 AI 管家调用（工具数 + 技能数 + 就绪）/ 给外部应用桥接」，附本地与远程访问的隐私提示。
- **本地服务安全与网络设置**：设置页新增「本地服务安全」卡（API 访问令牌）与网络卡；`security.api_token` 生效优先级为命令行参数 > 环境变量 `LAH_API_TOKEN` > 设置；新增自定义 HuggingFace 镜像、网络代理（镜像到 `HTTP_PROXY` 等环境变量）与开机自启（`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 写入 `LocalAIHub.exe --minimized`，卸载器清理，`desktop_app` 支持 `--minimized`）；下载源支持代理；外部 MCP 提交前确认；模型库显示体积并校验文件完整性。
- **在线更新卡增强**：新增自动检查开关、更新通道、跳过此版本（`online.app_update.skipped_version`）与 Markdown 更新说明渲染；被跳过的版本不再弹横幅；沿用签名 `latest.json` 验签、健康检查回滚与断点续传。
- **诊断包与数据目录迁移**：新增 `GET /api/diagnostics/bundle` 与 `DiagnosticsService.export_bundle_zip`（脱敏报告 + 系统摘要 + 日志尾部 zip），简单设置页「导出诊断信息」走该 zip；数据目录迁移（复制 + 校验关键文件 + 写 `migration-pointer.json`）在打包运行时把 `HKCU\Software\LocalAIHub\DataDir` 指向新目录，重启后自动生效，旧目录保留不删，失败回滚半成品。
- **备份扩展**：`BackupService.export_bundle` 纳入漫剧项目摘要与作品索引，导入已有项目保守跳过不覆盖；导出成功记录 `backup.last_backup_at`。
- **首次切换专业模式确认与崩溃提示**：简单→复杂首次切换弹出确认，取消保持简单模式（`ui.complex_notice_shown` 持久化）；上次异常退出时给一次性提示（`ui.crash_notice_shown`）。
- **`docs/CLOUD_READINESS.md`**：写清可扩展云端的架构边界——稳定 ID（`image: / file: / chat: / drama:`）、ISO-8601 时间戳、数据访问 / 业务服务与 UI 解耦、不硬编码本地路径、导出 / 备份可复用与后续云端同步扩展点。
- **测试**：新增 `tests/test_v015_workbench.py`、`tests/test_v015_drama.py`、`tests/test_v015_update_security.py`、`tests/test_v015_works_storage.py`、`tests/test_v015_simple_onboarding.py`，并更新受影响的双模式界面 / 桌面 / 托盘 / 引导 / 漫剧 / 设置等测试。

### Changed

- 专业模式导航 9 组：总览 → 工作台 → AI 漫剧 → 我的作品 → 模型中心 → 部署与资产 → 方案与性能 → 智能管控（首位接入总览）→ 系统设置；简单模式 6 项：首页 / 工作台 / 我的作品 / 模型下载 / AI 漫剧 / 设置。
- 设置结构新增 `ui.complex_notice_shown`、`ui.crash_notice_shown`、`backup.last_backup_at`，纳入 `settings_service` 默认值与校验；界面标记与备份时间统一走服务层写入。
- 版本统一 0.15.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、`CHANGELOG`、`scripts/check_version.py`）。

## [0.14.0] - 2026-12-22

界面体验大版本：简单 / 专业两套完整界面、导航重排、默认落点「工作台」、彻底移除按钮焦点方框、全新应用图标。应用显示名保持 `Local AI Hub` 不变，内部包名 / 数据目录 / AppId / 安装目录保持兼容。

### Added

- **简单模式独立信息架构**（`src/local_ai_hub/desktop/pages/simple.py`）：左侧仅保留 首页 / 工作台 / 模型下载 / AI 漫剧 / 设置 5 个入口；首页 3 大卡片（和 AI 聊天、画一张图、做 AI 漫剧）用自然语言显示「模型已准备好 / 还需要下载」；模型下载按用途分组大卡片，单击「下载并使用」直接提交部署并显示进度，已安装可「打开使用」；设置仅保留使用模式、新手引导、在线更新（可一键下载并安装）、数据目录、关于/帮助；错误提示转为通俗中文 + 下一步。
- **专业模式保留全部功能与 19 个页面**（四档位、模型目录/模型广场/在线更新、模型库、部署任务、本机扫描、性能中心、智能管家、外部工具、MCP、技能、系统体检、模式与开关、编程接入、AI 漫剧等），两套界面共用同一后端与模型数据。
- **`scripts/generate_app_icon.py`**：纯 QPainter 生成 A/B 两版图标（叠层窗口/节点树）并按 A 版输出 9 帧 `app.ico`（16/20/24/32/40/48/64/128/256）与 512px `app.png`；`docs/assets/app-icon.png` 供 README 引用，`docs/design/` 保留 A/B 预览。
- **`tests/test_v0140_dual_mode_ui.py`**：覆盖显示名保持、焦点 QSS/点击清焦点、导航分组顺序、简单 5 项/复杂 8 组、默认落工作台、模式切换即时重建、简单首页/下载/设置、友好错误、引导完成与跳过跳转工作台、图标多尺寸与窗口图标。

### Changed

- 侧栏导航顺序：专业模式为 总览 → 工作台（含编程接入）→ AI 漫剧 → 模型中心（模型目录/模型广场/在线更新）→ 部署与资产（模型库/部署任务/本机扫描）→ 方案与性能 → 智能管控 → 系统设置；简单模式固定 5 项。
- 首次引导完成/跳过与已有用户启动均默认进入「工作台」；总览/首页仍可点击；模式切换立即重建侧栏、页面缓存与顶栏可见项，并落回工作台。
- 简单模式工作台改为任务入口（聊天/画图/AI 漫剧自动选最佳可用模型）+ 大输入框 + 一个大按钮，默认参数全自动；无模型时只给「一键下载推荐模型」。
- 版本统一 0.14.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、`CHANGELOG`、`scripts/check_version.py`）。
- 文档（README / USER_GUIDE / DEVELOPMENT / SECURITY / DESKTOP）与 `00_协作` 广播板/变更通告同步。

### Fixed

- **焦点方框彻底去除**：`theme.py` 将全局 `QPushButton/QToolButton/QCheckBox/QRadioButton:focus` 的 `outline` 设为 0，保留 `QLineEdit/QComboBox/SpinBox:focus` 的可见焦点边框；`make_button` / `pill_button` 点击后 `clearFocus()`，顶栏模式切换、主题按钮、侧栏导航与胶囊按钮点击后不再出现方框。
- 启动时同步读取持久化模式，专业模式用户不会看到简单侧栏闪烁或空白页；模式切换/托盘切换后自动落回工作台。
- 应用图标替换为高辨识度的叠层窗口 + 部署节点设计（16px 托盘清晰，深浅背景均可辨识）。

## [0.13.2] - 2026-12-22

更新体系三项实用增强（不上 bsdiff / P2P / WSUS 等重方案；无 Authenticode 证书，继续使用 Ed25519 + SHA-256 并在 SECURITY.md 说明边界）。

### Added

- **签名静态 Manifest 多源更新**：`latest.json`（schema/version/published_at/min_version/notes/release_url/package{name,kind,size,sha256,signature}/download_urls）与 `latest.json.sig`；`settings.online.app_update.manifest_urls` / 环境变量 `LAH_APP_UPDATE_MANIFEST_URLS`（多候选）与 `LAH_APP_UPDATE_MANIFEST_URL`、`LAH_APP_UPDATE_USE_MANIFEST`（优先级清晰）；客户端按顺序拉取候选，先 Ed25519 验签再解析比较版本，首候选成功后跳过回退，全部失败回退 GitHub API / Supabase / 缓存；签名错误、网络失败、低于 `min_version` 给中文提示并拒绝自动下载；发布脚本生成并校验 `latest.json` + `.sig`；文档补充国内 CDN/对象存储接入。
- **安装后健康检查 + 自动回滚**：新增 `LocalAIHub.exe --health-check [--data-dir]` 无界面健康检查（数据目录可写、PySide6/关键模块导入、完整性/授权状态，输出 JSON 到 stdout 与 `<data_dir>/updates/health_check.json`，失败退出码 4）；升级脚本在隐藏备份当前安装目录到 `<data_dir>/updates/rollback/previous`（robocopy，排除数据/缓存）并写 `pending.txt`，静默安装后隐藏运行新版 `--health-check`（默认 45s 超时，PowerShell `WaitForExit`/`Kill`），成功清理备份/标记并重启新版，Setup 失败/健康失败/超时自动 robocopy 恢复上一版并重启，日志写 `<data_dir>/updates/apply_update.log`；新增 `pending_update_recovery` / `cleanup_pending_update` 与 `app_update_status.recovery_notice`（同步页展示），兼容取消/断电中断恢复提示、单实例与数据保留；`install_app_update` 结果记录 `rollback_supported/backup_dir/pending_marker`。
- **更新包断点续传**：curl 与 httpx 下载路径统一支持 `.part` 续传（curl `-C -`、HTTP `Range`/`206 Content-Range`）；服务器忽略 Range（HTTP 200）、返回 416 或续传范围不匹配时清理 `.part` 从头重下；大小/SHA-256 不一致清理缓存并重试一次；保留 `--speed-time/--speed-limit/--max-time` 慢速超时与实时速度显示；签名清单内多个下载 URL 按顺序镜像回退；SHA-256 与 Ed25519 签名都通过才允许安装。
- 测试：`tests/test_update_v0132.py` 覆盖 manifest 验签/多源回退/中文错误/最低版本/CDN 镜像、`.part` 续传/Range 忽略/416/哈希重试一次/curl 续传参数、健康检查 CLI、批处理成功/健康失败/超时/Setup 失败回滚实跑、断电中断恢复提示与清理。

### Changed

- 版本统一 0.13.2（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`、`CHANGELOG`、`scripts/check_version.py`）。
- 发布产物新增 `latest.json`、`latest.json.sig`（GitHub Release 共 8 个资产）；README / USER_GUIDE / DEVELOPMENT / SECURITY / DESKTOP 与 `00_协作` 广播板/变更通告同步更新。

## [0.13.1] - 2026-12-22

修复 Windows 后台周期性弹出终端黑框：定位到外部工具 Blender MCP 的 5 分钟自愈计划任务/HKCU Run 使用 `powershell.exe -WindowStyle Hidden`（交互会话仍会闪现控制台），改为 `wscript.exe` 隐藏包装；同时统一全仓后台子进程的 Windows 隐藏执行参数，补齐 AI 漫剧 ffmpeg 与在线更新脚本启动遗漏，并增加回归测试。

### Fixed

- **后台周期性终端黑框根因**：本机 `BlenderMCP-Watchdog` 计划任务（`PT5M`、`InteractiveToken`）与 HKCU Run `BlenderMCP` 直接启动 PowerShell；即使 `-WindowStyle Hidden` 仍会在交互桌面短暂创建控制台。新增 `run_blender_mcp_hidden.vbs`（`WScript.Shell.Run(..., 0, False)`）并把任务动作与 Run 值改为 `wscript.exe //B //NoLogo`，保留 Blender MCP 8765/9876 自愈能力且不再弹窗。其他软件的自启动项未改动。
- **统一隐藏子进程封装**：新增 `src/local_ai_hub/winproc.py::hidden_subprocess_kwargs()`，Windows 下同时传 `CREATE_NO_WINDOW` + `STARTUPINFO(STARTF_USESHOWWINDOW, SW_HIDE)`，后台/更新脚本额外带 `CREATE_NEW_PROCESS_GROUP`；覆盖硬件探测（`hardware.py`、`lifecycle/core/hardware.py`）、Python 探测（`config.py`、`envpython.py`）、部署 runner/process manager、Ollama、外部 MCP stdio、AI 漫剧 ffmpeg、在线更新 curl/安装脚本及 `scripts/check_catalog_bump.py`。
- **更新器无黑框**：`install_app_update` 启动 `apply_update.bat` 去掉与 `CREATE_NO_WINDOW` 互斥的 `DETACHED_PROCESS`，改为隐藏 `cmd.exe /c`（新进程组 + SW_HIDE + stdin/stdout/stderr DEVNULL）；批处理重启新版/旧版改用 `start "" /B`；Inno 静默安装与安装后 `--security-status`（`SW_HIDE`）保持无窗口。
- **AI 漫剧 ffmpeg**：`FFmpegComposeProvider._concat` 补上隐藏窗口参数与 stdin DEVNULL，避免后台合成弹终端。
- **排查证据**：`docs/audit-2026-12-22/v0.13.1-terminal-window-root-cause.md` 记录进程/计划任务/Run/启动文件夹/更新残留与全仓审计结果。

### Added

- `tests/test_windowless_v0131.py`：逐一断言所有后台子进程封装在 Windows 下传入 `CREATE_NO_WINDOW` + `STARTUPINFO SW_HIDE`（禁止 `DETACHED_PROCESS`/`shell=True`/`os.system`），并包含 AST 源码审计；更新 `tests/test_app_update.py` 断言 curl 下载与更新脚本启动隐藏；既有托盘隐藏/后台继续运行与静默更新测试保持通过。

### Changed

- 版本统一 0.13.1（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`）；`LocalAIHub.version.txt` 修正 PE `filevers/prodvers` 为 `(0, 13, 1, 0)`。

## [0.13.0] - 2026-12-22

主发行由 PyInstaller onefile 单文件 EXE 切换为 **Inno Setup + PyInstaller onedir Windows 安装体系**：共享运行时目录、免管理员用户级安装、自定义安装/数据目录、开始菜单/桌面快捷方式、添加删除程序与 App Paths 登记、静默安装/覆盖升级/卸载；在线更新改走 Setup 静默覆盖。

### Added

- **onedir 构建**：`LocalAIHub.spec` 改为 `EXE(exclude_binaries=True)` + `COLLECT(name="LocalAIHub")`，产物 `dist\LocalAIHub\LocalAIHub.exe` + `_internal`（Qt/Python/VC runtime/资源共享，不再每次启动解压到 `%TEMP%`）。`scripts\build_desktop.ps1` 两遍构建后在最终目录刷新并回填 `_internal\local_ai_hub\data\integrity_manifest.json(.sig)`。
- **多文件完整性清单**：`security/integrity.py` 识别 onedir 的安装根目录；`scripts/release_security.py` 新增 `--onedir-root` 与 `--asset-name`，清单覆盖 EXE + `_internal` 下 Qt/Python/VC runtime/`integrity*.pyd`/`base_library.zip` 等 16 个关键文件，保留 Ed25519 签名验签与反调试。
- **Inno Setup 安装器**：`installer/LocalAIHub.iss` + `scripts/build_installer.ps1`（工具经 winget `JRSoftware.InnoSetup` 正规安装）。用户级默认 `%LOCALAPPDATA%\Programs\Local AI Hub`，`/ALLUSERS` 所有用户安装到 `Program Files`；`/VERYSILENT /DIR= /DATADIR= /LOG=`；数据目录自定义页（`/DATADIR=`/`--DATADIR=`）；创建/勾选开始菜单与桌面快捷方式；登记 ARP（DisplayName/DisplayVersion/Publisher/InstallLocation/DisplayIcon/UninstallString）、App Paths、`Software\LocalAIHub\DataDir`；安装后校验关键运行文件并执行 `--security-status`；卸载默认保留数据、询问或 `/DELETEDATA=1` 删除，并清理快捷方式/注册表/安装目录。（历史行为；相关行为已在 `[0.31.0]` 收紧为不按进程名强杀、默认保留全部数据、`/DELETEDATA=1` 仅清理确认归属目录的白名单应用状态文件且不递归删目录，详见上方条目。）附 NSIS 对照脚本 `installer\LocalAIHub.nsi`（仅 A/B，不进入主发行）。
- **数据目录与迁移**：`config.py` 新增安装器注册表 DataDir（frozen 时 HKCU 优先、HKLM 次之，源码模式忽略）；优先级 `--data-dir` > `LAH_DATA_DIR` > 注册表 DataDir > `%LOCALAPPDATA%\LocalAIHub\data`；`migrate_legacy_data` 首次启动复制旧默认目录的设置、生命周期与漫剧项目（不覆盖、不删旧数据，幂等标记）。
- **在线更新 Setup 路径**：`app_update.py` 优先选择 `LocalAIHub-Setup-*.exe` 并记录 `package_kind/asset_name`；安装版生成 `apply_update.bat` 等待退出后 `/VERYSILENT` 覆盖安装到同一 `/DIR` 与 `/DATADIR`，成功后重启新版，失败记录日志并重启旧版，保留安装包与手动下载兜底；源码/便携模式给出手动运行 Setup 指引。
- **测试与文档**：新增 `tests/test_installer_v0130.py`（安装器契约、onedir 清单、数据目录优先级/迁移、Setup 资产选择与静默安装脚本）；更新 `test_app_update.py` 文案断言；更新 README、USER_GUIDE、DEVELOPMENT、SECURITY、DESKTOP 与广播板/变更通告。

### Changed

- 版本统一 0.13.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`）。
- 发行资产改为 `LocalAIHub-Setup-0.13.0.exe` 及 `.exe.sha256/.exe.sig/.integrity.json/.integrity.json.sig/.pubkey`。

### Verification

- A/B（本机）：onefile v0.12.8 构建 156.5s / 55.7MB / 冒烟 13.3s / 运行期生成 `_MEI*`；onedir+Inno 构建 143.3s + 20.9s / Setup 40.9MB / 安装后 128MB / 冒烟 11.3s / 无 `_MEI*`；NSIS 构建 44.7s / 40.0MB / 安装后 123.4MB / 冒烟 11.5s；两者卸载均无程序/注册表残留（Inno 修删除空的开始菜单目录），数据默认保留。
- 本机静默安装（自定义目录/数据目录）→ 覆盖升级保留数据 → `--security-status` exit 0（16 文件）→ `--smoke-test` exit 0 → 卸载 `/DELETEDATA=1` 清理程序/快捷方式/ARP/App Paths/数据。（历史记录；旧版 `/DELETEDATA=1` 的递归数据删除行为后来已收紧，现状见 `[0.31.0]` 安装器数据保护条目与 `docs/DESKTOP.md`。）

## [0.12.8] - 2026-12-22

桌面易用性修复：去掉左侧导航按钮点击后的可见焦点方框；把环境引导从侧栏独立分组收敛为「首次进入软件自动展示一次 + 系统设置页入口重开」，兼容旧用户迁移且首次跳过不阻塞主界面。

### Changed

- **左侧导航按钮去除点击焦点方框**：`desktop/theme.py` 新增精确选择器 `QPushButton[nav="true"]:focus { outline: 0; outline-offset: 0; }`，仅隐藏侧栏导航按钮的焦点轮廓；全局 `QPushButton:focus` / 输入框焦点环保持原样，导航按钮不设 `NoFocus`（保留键盘可访问性）。`desktop/main_window.py::_open_group` 在点击导航后 `clearFocus()`，避免鼠标点击残留焦点框。
- **环境引导入口收敛**：从 `NAV_GROUPS` 移除独立「环境引导」分组/侧栏入口（侧栏变为 8 个顶级分组、19 个入口）；`onboarding` 页面、`PAGE_MODULES` 内部路由与 `LEGACY_PAGE_KEYS` 保留，供设置页入口和冒烟测试使用。首次进入软件自动展示一次向导，`lifecycle/settings.json` 新增 `onboarding.first_run_done` 持久化并在展示时立即置真：跳过/完成由 `onboarding.json` 记录状态，中途关闭也不会下次重复弹出；`LAH_SKIP_ONBOARDING=1` 仍可跳过自动展示。
- **旧用户迁移**：`SettingsService._load` 检测到已有 `settings.json` 但缺少 `onboarding` 字段（<=0.12.7 用户）时，将 `first_run_done` 视为 `True`，升级后不重复弹向导；新装数据目录无 settings 文件时保持 `False`，首次进入自动展示。跳过引导的确认文案与 toast 改为指向「系统设置」页。
- **系统设置页新增新手引导入口**：`desktop/pages/settings.py` 新增「新手引导」卡片与「重新打开新手引导」按钮，点击调用 `navigate("onboarding")` 进入原向导流程/页面（无生命周期环境时给出提示不崩溃）。

### Tests

- 更新/新增：`tests/test_theme.py`（QSS 精确规则断言 + 鼠标点击侧栏导航后焦点清除、普通按钮/输入框焦点规则保留）、`tests/test_onboarding_desktop.py`（首次自动显示且持久化、跳过回主界面并持久化、设置页入口重开、侧栏无独立入口、旧版 settings 迁移不自动弹）、`tests/test_desktop.py`（侧栏 8 分组/19 入口与设置页按钮）。2026-12-22 全量分段 pytest、ruff、mypy 与版本/锁文件校验通过。

### Engineering / Docs

- 版本号升级到 0.12.8：`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`。README、`docs/USER_GUIDE.md`、`docs/DESKTOP.md`、`docs/DEVELOPMENT.md`、`docs/FEEDBACK.md`、`docs/SECURITY.md` 同步入口收敛与焦点修复说明。
- 重新构建 `dist\LocalAIHub.exe`（`scripts/build_desktop.ps1` 安全流水线），更新桌面快捷方式，执行 `--smoke-test` 与 `--security-status`；生成 `LocalAIHub-0.12.8.exe` 及 `.sha256` / `.sig` / `.integrity.json` / `.integrity.json.sig` / `.pubkey`，发布 GitHub Release v0.12.8 并按约定只保留最新版本 Release/tag/资产。

## [0.12.7] - 2026-12-22

落地「防逆向 / 防篡改组合防护」：离线 Ed25519 完整性清单与启动校验、更新包签名验签、轻量反调试检测、可选离线授权码；默认不启用授权，源码/dev 模式自动跳过严格校验，安全降级不静默崩溃。

### Security

- **完整性清单与启动校验**：新增 `src/local_ai_hub/security/`——`ed25519.py` 纯 Python RFC 8032 签名/验签（无额外三方依赖、离线可用），`integrity.py` 确定性清单（schema=1、algorithm=ed25519、文件相对路径 → SHA-256）。frozen 模式下 `verify_startup_integrity` 校验内嵌清单签名与关键打包文件哈希，状态 `ok / skipped / unavailable / tampered`；篡改时中文提示并进入安全降级（在线更新停用），不静默崩溃；缺失清单 / 无公钥仅记 `unavailable` 降级，不误伤。源码/dev 模式自动 `skipped`。
- **发布签名与更新验签**：`trusted_keys.py` 内嵌发布公钥（`lah-release-2026-01`）与授权公钥（`lah-license-2026-01`），私钥保存在本地 `secrets/`（gitignore，绝不打包/提交）；`app_update.py` 解析 GitHub Release `.exe.sig` 侧车资产，下载后与安装前做 Ed25519 验签；frozen release 或缺签名强制拒绝，源码/测试兼容旧流程；被判定篡改时在线更新模块拒绝下载/安装。
- **轻量反调试**：`antidebug.py` 仅 frozen release 启用 `IsDebuggerPresent` / `CheckRemoteDebuggerPresent` 探测；命中只记录日志 + 窗口 toast + 0.25s 延迟，不杀进程、不对抗安全软件；`LAH_DISABLE_ANTIDEBUG=1` 关闭检测，`LAH_ANTIDEBUG_FORCE=1` 仅供测试。
- **可选离线授权**：`license.py` 支持 `LAH1.<payload_b64>.<sig>` 离线授权码（独立授权公钥 Ed25519 验签）；**默认不启用授权**（未设 `LAH_LICENSE_REQUIRED` 即安装即用、不绑定硬件，可把安装包发给别的电脑）；显式开启后支持有效期与可选 machine_id 绑定；无在线激活 / 服务端。`runtime_state.py` 进程内共享 tampered / debugger_detected / license 等安全状态。
- **启动自检与门禁**：`desktop_app.py` 启动执行安全自检并记录日志；`--security-status` 输出并写入 `<data_dir>/security-status.json`（JSON 含 integrity / anti_debug / license，正常退出 0、异常 2）；GUI 遇篡改弹中文警告并安全降级，反调试命中显示温和 toast；MCP stdio 同样做完整性 / 授权门禁；原托盘、单实例、冒烟逻辑保持不变。

### Added（构建 / 签名工具）

- `scripts/build_native_security.ps1`：Nuitka 4.4.4 `--module` 将 `security/integrity.py` 编译为本地 `integrity.cp314-win_amd64.pyd`（约 0.92MB；A/B 实测编译约 17.7–21.9s，首次自动下载 zig 后端约 129s）；成为有效项、默认纳入构建；Nuitka 未安装时可 `-AllowNativeFallback` 降级纯 Python。
- `scripts/release_security.py`：`keygen` / `show-public-key` / `build-manifest`（从 PyInstaller `build/LocalAIHub/PKG-00.toc` 选取关键打包文件生成并签名清单）/ `sign-file` / `verify-file` / `verify-manifest` / `make-release-assets`（产出 `LocalAIHub-<ver>.exe`、`.exe.sha256`、`.exe.sig`、`.integrity.json`、`.integrity.json.sig`、`.pubkey`）。
- `scripts/build_desktop.ps1` 升级为安全构建流水线：可选 Nuitka 编译核心模块 → PyInstaller 第一遍生成 toc → 生成并签名 manifest → PyInstaller 第二遍把签名清单嵌入 EXE；无本地私钥时退回单遍未签名构建（开发/分叉）。PyInstaller 阶段将 PATH 收敛为 Windows 系统目录，`LocalAIHub.spec` 同时过滤来自外部 PATH 的 ICU / OpenSSL / UCRT / API-MS DLL，避免 Anaconda 等自带旧 ICU（73）遮蔽系统 `System32\icuuc.dll` 导致冻结版 QtCore 报「找不到指定的程序」；`_show_failure_dialog` 在 offscreen 冒烟下跳过以免失败时阻塞。最终 EXE 53.1 MB（安全构建约 151.9s），真实 `--smoke-test` 与 `--security-status`（12 个关键文件完整性通过）均正常退出 0。
- `scripts/license_tool.py`：`keygen` / `issue` / `verify` / `fingerprint` 授权码 CLI。

### Changed / 测试

- 安全与验签相关测试：`tests/test_security_integrity.py`（完整性清单 / 启动校验 / 发布文件签名）、`tests/test_security_guard.py`（桌面安全守卫与降级提示）、`tests/test_update_signature.py`（更新包 `.sig` 验签与缺签名拒绝）；不汇总通过数量。

### Engineering / Docs

- 版本号升级到 0.12.7：`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`（本地包版本）；新增 [`docs/SECURITY.md`](SECURITY.md) 安全目标、防护分层、密钥管理、降级行为、反调试排障、授权边界与 A/B 评估结论；README、`docs/USER_GUIDE.md`、`docs/DEVELOPMENT.md`、`docs/FEEDBACK.md` 同步。
- A/B 评估结论：保留 PyInstaller + Nuitka 核心模块混合方案（Nuitka 编译 integrity 核心模块，PyInstaller 继续打包整个 PySide6 应用；风险低、可复现、离线可用）；未采用完整迁移 Nuitka standalone/onefile（PySide6 大型应用迁移风险高/耗时）、Cython（本机无 C 编译器，Nuitka 自带 zig 后端更合适）、UPX（本机无 upx、收益有限且提高杀软误报）、Themida/VMProtect/PyArmor（付费/许可限制，未购买未引入）。安全边界：没有绝对安全，目标是提高拆包 / 篡改 / 替换下载源成本；私钥绝不进客户端，客户端仅嵌公钥。

## [0.12.6] - 2026-12-22

桌面端新增 Windows 系统托盘常驻能力：主窗口关闭默认隐藏到托盘，后台服务、部署任务与 AI 漫剧任务及托管的 ComfyUI/Ollama 进程继续运行；托盘不可用或冒烟测试场景自动降级为正常退出。

### Added

- **系统托盘常驻**：启动后在 Windows 系统托盘驻留（复用 `assets/app.ico`），tooltip 显示应用名 / 版本 / 当前模式 / 运行状态 / 后台任务数；双击托盘图标或右键菜单「显示主窗口」恢复并激活主窗口。
- **关闭到托盘**：点击窗口 X / Alt+F4 默认只隐藏到托盘不退出（`setQuitOnLastWindowClosed(False)`）；后台服务、部署任务、AI 漫剧任务、ComfyUI/Ollama 等托管进程继续运行；托盘不可用（`QT_QPA_PLATFORM=offscreen`、无托盘环境）或 `--smoke-test` 自动降级为正常关闭退出。
- **托盘右键菜单**：显示主窗口、当前模式 / 后台任务数只读状态、简单模式 / 专业模式勾选切换、直达工作台 / 模型广场 / AI 漫剧 / 部署任务 / 设置（模式与开关）、「关闭窗口时最小化到托盘」勾选（默认开启，settings `tray.close_to_tray` 持久化，兼容旧配置）、「退出 Local AI Hub」。
- **首次隐藏提示**：第一次隐藏到托盘时仅弹一次系统托盘消息，说明「仍在后台运行，右键托盘图标退出」；settings `tray.hide_notice_shown` 持久化，不重复打扰。
- **干净退出路径**：仅菜单「退出 Local AI Hub」或关闭到托盘被禁用时，走强制退出标记 + 既有 `closeEvent` 正常清理流程（停引擎、回收 owned 子进程、关闭 MCP/HTTP、保存设置），退出不会再被隐藏逻辑拦截。

### Changed / 测试

- `MainWindow` 支持注入 fake tray 便于单元测试；新增系统托盘自动化测试（`tests/test_tray_desktop.py` 等）。

### Engineering / Docs

- 版本号升级到 0.12.6：`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`（本地包版本）；README 摘要与特性、`docs/USER_GUIDE.md` 系统托盘章节、`docs/DEVELOPMENT.md` / `docs/FEEDBACK.md` 当前版本口径同步更新。

## [0.12.5] - 2026-12-22

按 2026-12-22 只读质量审计（12 维度）落地第一批优先修复：统一全部 HTTP 工厂的安全防护链、补齐漫剧任务与部署/退出收尾的可靠性缺口、在线更新状态缓存加 TTL、修复一批易用性与文案失实问题，并恢复静态门禁全绿与 CI 桌面回归。

### Security

- **共享 HTTP 安全组件**：新增 `src/local_ai_hub/http_security.py`，统一安全响应头（CSP / nosniff / Referrer-Policy / Cache-Control）、Host 白名单（支持 IPv6 字面量与端口）、本地令牌鉴权（`secrets.compare_digest`，兼容 `X-API-Token` 与 `Bearer`，仅 `/api/` 且豁免 `/api/health`）、写请求同源 Origin/Referer 校验与 `Sec-Fetch-Site: cross-site` 拦截、应用层请求体上限（默认 16 MiB，超限 413，`/static/` 豁免）。`api.py`、`lifecycle/main.py`、`desktop/mcp_http.py` 三处工厂统一调用，消除两条绕过主防护链的独立 HTTP 入口。
- **非回环绑定强制令牌**：`cli.py` 与 `lifecycle/cli.py` 在绑定非回环地址且未配置令牌时拒绝启动（退出码 2，中文提示）；本机回环保持免令牌。
- **异常脱敏**：`mcp.py` 与 `lifecycle/api/routes_endpoints.py` 不再把原始异常文本/堆栈回传前端，改为友好中文提示 + 错误类别，详情仅写本地日志。
- 新增 `tests/test_http_security.py`（24 例）；既有 lifecycle 路由测试补齐 loopback `base_url` 与同源 `Origin` 头。

### Fixed（可靠性与稳定性）

- **漫剧任务启动对账**：`drama/store.py` 新增 `reconcile_stale_tasks()`，`DramaService` 启动时把上次进程遗留的 `queued/running` 任务标为 `failed`（「服务重启，任务已中断」），不再永久僵死。
- **漫剧任务取消**：新增 `POST /api/drama/tasks/{id}/cancel` 及 `DramaService.cancel_task()`，运行中/排队任务置 `cancelled`（404/409 语义正确、重复取消幂等）；流水线在阶段边界响应取消事件。
- **幂等重放不复用孤儿任务**：`drama/pipeline.py` 仅复用本进程活跃任务或终态成功任务，崩溃遗留的孤儿任务不再被幂等命中。
- **部署终态窄窗口竞态**：`lifecycle/deploy/engine.py` 的 `_locate` 以存储终态为准，终态已落盘而内存 `_active` 尚未弹出时，cancel/pause/cleanup 不再被误判为活跃。
- **退出收尾**：`engine.shutdown()` 取消排队 future 并短超时等待活跃 worker，随后 `ProcessManager.stop_all()` 回收托管的 ComfyUI/Ollama 等后台进程（仅 owned 进程，不误杀外部实例）；`lifecycle/container.py` 改为先停引擎再关存储；桌面端关闭时 Qt 线程池 `waitForDone(5000)`。
- **性能/资源**：`desktop/pages/drama.py` 新增 `on_hide` 停表 / `on_show` 恢复，隐藏期间跳过 1.5s 轮询的全量重建；向导完成页明示占位预览；`ProcessManager` 运行时日志按 2 MiB 上限轮转（`.1` 备份）；`lifecycle/services/discovery.py` 扫描增加 20s 墙钟 deadline（`LAH_SCAN_DEADLINE_SECONDS` 可配），到期截断并回传 `truncated`。
- 新增/更新测试：`tests/test_drama_pipeline.py`、`tests/test_drama_api_cli_mcp.py`、`tests/test_drama_desktop.py`、`tests/lifecycle/test_deploy_engine.py`、`tests/lifecycle/test_discovery.py`、`tests/lifecycle/test_process_manager.py`、`tests/lifecycle/test_deployment_ownership.py`。

### Changed（在线更新与易用性）

- **更新状态缓存 TTL/stale**：`app_update.py` 新增 `STATUS_CACHE_TTL_SECONDS = 300` 与 `STATUS_REFRESH_THROTTLE_SECONDS = 120`；`app_update_status()` 返回 `stale / cache_age_seconds / cache_ttl_seconds / refreshed`（原字段保留），过期快照打 `stale=True`，`allow_refresh=True` 时按节流窗重拉远端，失败回落旧快照。
- **关于页与帮助入口**：关于页改为动态显示 `APP_VERSION` 与当前目录版本，端口口径修正为「本地服务与 MCP 桥仅监听本机回环 127.0.0.1:8765」；新增「打开用户手册」「故障排查」按钮（本地 docs 优先，冻结/缺失回退 GitHub），反馈按钮指向 Issues 模板选择页。
- **深色主题与可访问性**：深色 `faint_fg` / `sidebar_version_fg` 由 `#5b6a7f` 提亮到 `#74849a`（对比度 ≥4.5 AA），浅色不变；移除全局 `* { outline: 0 }`，改为按钮/输入控件 `:focus` 可见焦点轮廓；`widgets.make_button` 为图标按钮补充 `setAccessibleName`。
- **错误提示与按钮忙态**：`desktop/workers.py` 新增 `format_error_for_user(exc) -> (摘要, 下一步建议)`（超时/权限/磁盘满/文件不存在/端口占用/网络失败/JSON 解析失败），原始堆栈只进日志；`base.py` 统一 `set_button_busy` 并接入设置端点增删探测与部署暂停/取消/续传。
- **文案与功能预期对齐**：`dashboard.py` 英文 eyebrow 改中文；`mcp.py` 标题去掉内部标识 `nl_control`；`workbench.py` 将 video/3d/audio 置灰并显示「后续版本开放」；`drama/providers.py` 超分标签改为「经 ComfyUI 工作流包可配 SeedVR2 7B int8，未内置本地推理器」；`static/index.html` 清理 `{TOOLS_ROOT}` 占位符。
- 修复 `desktop/pages/sync.py` 3 处 mypy 错误、`desktop/main_window.py` 与 `desktop/pages/drama.py` 各 1 处 mypy 错误；`ruff format --check` 恢复全绿。

### Engineering / CI / Docs

- 版本号升级到 0.12.5：`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt`、`uv.lock`（本地包版本 0.3.7→0.12.5，并补齐 `pyyaml` 依赖记录）；`scripts/check_version.py` 现在同时校验 `uv.lock` 本地包版本。
- CI：测试矩阵增加 **Python 3.14 观察位**（`experimental: true` + `continue-on-error`）；新增 **desktop-gui** job（Ubuntu + PySide6-Essentials，`QT_QPA_PLATFORM=offscreen` 运行 13 个桌面/GUI 测试文件）。
- 开发脚本：`scripts/dev.ps1` 新增 `-Desktop`、`scripts/dev.sh` 新增 `--desktop`（安装 `requirements-desktop.txt`）；`requirements-desktop.txt` 增加 `imageio-ffmpeg>=0.5,<1`。
- 文档：修正 `README.md`「SQLite 都不需要」等失实表述与旧版本示例，补充 v0.12.5 摘要；更新 `docs/DEVELOPMENT.md`、`docs/FEEDBACK.md`、`docs/USAGE.md`；`docs/ARCHITECTURE.md` 新增「部署边界：单机单实例」；`docs/USER_GUIDE.md` 新增「获取帮助与故障排查」；新建 `THIRD_PARTY_NOTICES.md`。

## [0.12.4] - 2026-12-22

补齐模型 / 运行时下载的实时速度与流畅进度展示，落地简单模式的模型广场、工作台与 AI 漫剧向导三条精简路径；专业模式保持原样。

### Added

- **下载实时速度与进度（模型部署 / 模型广场 / ComfyUI 模型文件 / Ollama pull / Python 运行时权重）**：`lifecycle/deploy/runner.py` 新增 `DOWNLOAD_PROGRESS_WINDOW = 0.5s` 时间窗与 `format_speed()`（B/s / KB/s / MB/s / GB/s 自适应，保留一位小数；0 或未知速度显示 `0 B/s`），回调由原先约 2% 一次改为时间窗驱动，开始 / 中途 / 结束均有清晰消息；兼容未知 Content-Length、speed=0、重试多源与进度回退。`engine.py::_update_progress` 把进度消息同步写入当前运行阶段的 `detail`，晚到回调不覆盖终态明细。`adapters/comfyui.py` 透传 runner 的进度消息；`adapters/ollama.py` 解析 `ollama pull` 输出中的百分比与速度；`adapters/python_runtime.py` 通过自定义 tqdm 进度行把已下载字节 / 百分比 / 实时速度推入阶段明细（原有日志输出保留）。`desktop/pages/deploy.py` 轮询签名纳入当前阶段 detail，速度变化即触发刷新。新增 `tests/lifecycle/test_download_speed.py`。
- **简单模式模型广场**：`pages/model_plaza.py` 简单模式隐藏专业筛选，卡片仅保留「下载并使用 / 打开使用」单一主按钮与进度 / 速度透传；专业模式保持原样。新增 `tests/test_simple_mode_plaza_workbench.py`。
- **简单模式工作台**：`pages/workbench.py` 简单模式收敛为聊天 / 画图 / AI 漫剧三个入口，自动选择已安装的支持模型，隐藏全部高级参数与 ComfyUI 细节；专业模式不变。
- **简单模式 AI 漫剧向导**：`pages/drama.py` 按模式分支，简单模式为「一句话想法 + 题材 → 一键生成 → 进度 → 继续生成 / 重新生成」向导，参数全部默认；专业模式原页面零改动。新增 `tests/test_drama_wizard.py`。

### Changed

- `tests/test_desktop.py` 旧用例最小适配到 complex 夹具，`tests/test_drama_desktop.py` 夹具固定 complex；其余既有测试覆盖保持不变。

## [0.12.3] - 2026-12-22

修复 v0.12.0 / v0.12.1 在线更新“点了没反应”的问题并补齐可观测进度。

### Fixed

- **顶部横幅「查看更新」点了像没反应**：v0.12.0 的 `focus_app_update()` 只刷新状态，不会滚动到页面最下方的「软件本体更新」卡片；当用户已经位于在线更新页中部时，界面完全不变。现在 `focus_app_update()` 会在页面布局完成后主动滚动并把软件更新卡片带到视口内（`QTimer` 立即 + 120ms 两次校正）。
- **「下载更新」长时间停在「下载中…」且无任何进度**：原实现只把按钮改成「下载中…」，日志区直到下载结束才写内容；在 Windows 上 Python/httpx 的 TLS 流可能被压到约 20–30 KB/s（56 MB 需要半小时以上），看起来像卡死。现在 `app_update.download_app_update()` 在 Windows 真实下载时优先调用系统自带 `curl.exe`（仍先经 httpx 解析重定向并逐跳校验 GitHub / `*.supabase.co` 白名单，仅允许 HTTPS），并通过 `--speed-time 30 --speed-limit 8192` 对停滞/超低速连接自动中止并重试一次；失败时删除 `.part` 并给出可读错误。`curl` 不可用或测试注入 `transport` / `client_factory` 时仍走原 httpx 路径。
- **下载进度可见**：在线更新卡片新增进度区，200ms 轮询 `.part` 文件大小，显示「正在连接更新服务器…」→「正在下载更新包：x MB / y MB（n%）· speed/s」→「下载完成，正在校验 SHA-256…」；完成后自动刷新状态并显示校验/安装结果，不再只留一个「下载中…」按钮。

### Added

- **顶部更新横幅增加「立即更新」一键按钮**：可下载时显示；点击后自动跳到在线更新卡片并立即开始下载（已下载则进入安装确认）。
- 新增 `tests/test_app_update.py::test_download_app_update_prefers_curl_and_cleans_part` 与 `tests/test_desktop.py::test_update_banner_scrolls_to_card_and_quick_updates` 覆盖 curl 下载路径、查看更新滚动定位与立即更新按钮。

## [0.12.2] - 2026-12-21

按「普通用户视角评审 v0.12.1」报告（P1 ×5、P2 ×10、P3 ×6，无 P0）逐条改进。本版只改桌面端体验与软件更新措辞，服务层 / API 行为不变。

### Fixed

- **P1-1 小窗口（1180×760）总览页横向裁切**：`desktop/widgets.py` 新增 `ResponsiveGrid`（按卡片最小宽度与 `col_options` 在 resize 时重排列数，水平策略 `Ignored`）与 `AdaptiveRow`（主区块 + 侧区块，宽度低于 `stack_below` 或两者最小宽之和时自动上下堆叠）。总览页 4 张统计卡 / 4 张档位卡 / 底部资产·推荐双卡、模式与开关页两张模式卡、模型广场卡片列表改用两者，窄窗下自动变 2×2 / 单列，页面不再出现右缘裁切；顶栏副标题改用新 `ElidedLabel`（`text()` 仍返回全文，超宽时省略号显示、悬停见全文），窄窗不再把顶栏挤出边界。
- **P1-2 首启冷启动近乎空白**：`pages/onboarding.py` 新增 `_render_loading_skeleton()`——首次体检进行中即显示 hero 标题、不确定进度条（`QProgressBar#skeletonProgress`）、三步检测说明、3 条 `#skeletonBar` 骨架占位条与提示语（新增主题令牌 `skeleton_bg` 与对应 QSS），不再只有一行灰色文案。
- **P1-3 推荐清单露出英文用途 ID**：新增 `_purpose_names()`（用途 id → 中文名），`_plan_summary` 显示 `用途：AI 漫剧全套` 等中文名，不再出现 `用途：drama`。
- **P1-4 离线 / 未配置时更新检查被报成「失败」**：`app_update.py` 新增 `is_offline_update_message()` 与 `APP_UPDATE_OUTCOMES`，`check_app_update()` 在报告中写入 `outcome`（`update_available | up_to_date | newer_local | offline | not_configured | error`）；所有更新源都因离线 / 无法连接失败时，`message` 改为中性文案「当前网络不可用（或处于离线模式），暂时无法检查软件更新；联网后点击「检查软件更新」重试即可」，技术细节仍保留在 `errors`。在线更新页按 `outcome` 设置徽标（可更新 / 已是最新 / 离线 / 未配置 / 检查失败），离线时标题不再含「失败」、明细标题标注「（技术细节）」、错误行以「· 离线说明」弱化展示；`_update_outcome()` 对旧版报告（无 `outcome` 字段）兜底推导；主窗口 / 在线更新页 / 设置页的检查完成 toast 在离线与未配置时改用 info 语气。
- **P1-5 漫剧页能力标签行溢出**：`pages/drama.py` 页面头部能力标签行改用 `FlowLayout` 换行；底栏按钮不再被挤出右缘。
- **P2-1 模式与开关页露出英文功能键名**：`pages/runtime_settings.py` 删除开关行里的英文 `flag` 标签，改为悬停 tooltip「功能标识：…」；助手模型与 Python 解释器下拉框改为可省略的紧凑显示（解释器项显示 `Python 3.x · 来源`，完整路径放 tooltip）。
- **P2-2 技能页数据集贴出 Python 字典原文**：新增 `dataset_summary()`，把注册表里的原始 dict 格式化为「13 类数据 · 共 3,080 条记录 · 覆盖 23 个技术栈 · 数据文件 13 个 · 技术栈文件 23 个」式中文摘要；「已应用于 / 标签」胶囊改用 `FlowLayout` 换行。
- **P2-3 档位页露出 `tier_budget`**：新增 `PRESSURE_BASIS_LABELS` 与 `pressure_basis_text()`，「档位固有压力」脚注显示「按当前档位的显存 / 内存预算上限估算」；品类规划卡徽标改用 `category_label()` 中文名。
- **P2-4 剧集标签重复「第 1 集 · 第 1 集：未命名漫剧」**：新增 `episode_label(index, title)`，去除标题里已有的「第 N 集：/· /:/-」前缀并避免重复，空标题回退「未命名剧集」；剧集下拉、看板标题、导出文件、新增 / 删除 toast 与确认框统一使用。
- **P2-5 新建项目 toast 过长、当前项目不醒目**：`quick_create_blank_project` toast 精简为「已创建空白项目「…」· 请在下方选题材并生成分镜」；项目库卡片给当前打开的项目加「当前打开」徽标。
- **P2-6 用途页上半屏空旷**：本机检测摘要独立成行、图例说明移到底部，用途卡上移；组件徽标改为 `FlowLayout` 换行。
- **P2-7 ✓ ⚠ ✕ 等符号在部分环境显示为方框**：`theme.apply_theme` 在 Windows 上把全局字体设为多字体回退链 `Microsoft YaHei UI → Segoe UI → Segoe UI Symbol → Segoe UI Emoji`，QSS 的 `font-family` 同步追加 `Segoe UI Symbol / Segoe UI Emoji`，让 ✓ ↓ ① 等符号由 Segoe UI Symbol 渲染。
- **P2-8 模型库与扫描页计数口径不一致**：模型库页「本机已接入」与「本机扫描 · 扫描模型单元」两处各加一行口径说明；扫描页未扫描提示追加同样的括号说明。
- **P2-9 编程接入页暴露环境变量与命令行术语**：`pages/coding_tools.py` 按当前模式渲染——简单模式只保留介绍、一键接入按钮与「已收起」提示，服务地址 / 模型路径 / 配置文件 / 可执行程序 / 原设备份 / 启动命令 / 启动脚本 / 安装提示 / 复制启动命令按钮只在专业模式显示；新增 `on_settings_changed()` 在模式切换后即时重绘；标题 + 3 枚徽标 + 3 个按钮拆为两行（按钮行 `FlowLayout` 换行）修复 1180 宽 21px 溢出。
- **P2-10 性能中心指纹行溢出**：长 SHA 指纹截断为前 16 位 + `…`，全文放 tooltip。
- **P3 若干**：MCP 页源码运行时的 stdio 示例命令由 `sys.executable` 改为通用 `python`（不再泄漏 `.venv\Scripts\python.exe` 路径；打包版仍用 EXE 路径）；Toast 增加自动换行并限制最大宽度；小宽度顶栏副标题省略号显示。
- 评审曾报告「✓ ⚠ ✕ 显示为方框」：确认主因是评审离屏环境字体库为空，已用真实字体环境复测并补足字体回退链；`tests/test_user_review_fixes.py` 覆盖。

### Added

- 新增 `tests/test_user_review_fixes.py`（12 项）：`episode_label` 去重、`dataset_summary` 格式化、`pressure_basis_text`、`is_offline_update_message`、`_update_outcome` 兼容与徽标映射、离线 / 错误 / 未配置三种 `check_app_update` outcome、`ResponsiveGrid` / `AdaptiveRow` / `ElidedLabel` 行为、主题字体回退链、1180×760 总览无横向溢出、离线更新状态文案、编程接入简单 / 专业模式差异、首启骨架屏与中文用途名、MCP stdio 示例命令。
- 测试总数增加 12 项；`ruff` / `scripts/check_version.py` 通过。按要求本版**不覆盖** `dist\LocalAIHub.exe`（保持桌面快捷方式指向的 v0.12.0）也不发布 / 提交 / 推送 GitHub / Supabase；v0.12.2 EXE 单独输出到 `dist\release\LocalAIHub-0.12.2.exe` 并用临时 data-dir + `LAH_DISABLE_NETWORK=1` 跑通 `--smoke-test`。

## [0.12.1] - 2026-12-21

### Added

- **深色 / 浅色双主题（桌面端）**：`desktop/theme.py` 重构为完整令牌表 + `string.Template` QSS 模板——`DARK`（与 v0.12.0 黑底白字 / 柠檬绿强调视觉逐色一致，`#070b12 / #0c131e / #d9ff5b / #f4f7fb` 等全部保持原值）与 `LIGHT`（浅色底 `#f3f6fa` / 卡片 `#ffffff` / 深色文字 `#15202e` / 深橄榄绿强调 `#4d7c0f`）两套约 140 个语义令牌，覆盖背景、卡片、文字层级、边框、hover、选中态、危险 / 成功 / 警告色、徽标 8 种色调、Toast、输入框 / 禁用态、下拉弹层、复选框、进度条、滚动条、表格 / 表头 / 列表、菜单 / 工具提示、分隔条、更新横幅、引导步骤条、日志框、顶部状态胶囊与自绘控件（品牌标、环形仪表、开关、图标）。`apply_theme(app, theme="dark"|"light")` 原地更新 `COLORS`（已 `from .theme import COLORS` 的模块无需改动即可读到新值）、切换 Fusion `QPalette` / 全局 QSS 并返回规范化主题名；`normalize_theme / build_qss / palette_for / current_theme / repolish / refresh_widget_tree / accent_for / tier_color` 作为公共 API。
- **主题持久化与即时切换**：生命周期设置新增 `ui.theme`（`dark | light`，默认 `dark`；`DEFAULT_SETTINGS["ui"]`、`SettingsService.set_theme()`、`describe()` 返回 `ui` 与 `themes`，`PUT /api/settings` 同样生效并可校验），非法值 / 非字符串 / ui 未知键返回 `SettingsError`（`ui.theme must be one of dark, light`），损坏的存储值在桌面端规范化回 `dark` 不崩溃。主窗口 `__init__` 读取并应用已保存主题（重启恢复）；顶栏右上角新增一键切换按钮 `theme_btn`（深色时显示 "浅色模式" + `sun` 图标，浅色时显示 "深色模式" + `moon` 图标，`toggle_theme()`）；`set_theme(theme, persist=True)` 立即切换全应用（`QApplication.setStyleSheet` 全窗口生效 + 页面 `on_theme_changed()` 重建内联着色内容 + `refresh_button_icons()` 重绘全部按钮图标 + 自绘控件 `update()`），并写入 `settings.json`；设置页新增「外观主题」卡片（`theme_combo`：深色模式（默认）/ 浅色模式、`theme_state_label`、`apply_theme_choice()`，与顶栏状态双向同步）。
- **主题化迁移（清除全部深色硬编码）**：`desktop/` 下除 `theme.py` 外不再有任何 `#hex` / `rgba(...)` 硬编码——引导页步骤条（`stepChip[state=active|done|pending]`、`stepNum` / `stepTitle` 角色状态）、`assetRow` / `optRow[selected]` / `logBox` 改为动态属性 + 全局 QSS；Supabase 密钥状态 `keyState[state=saved|none]`；更新横幅 `updateBanner` / `updateBannerLabel`；子导航 `subnavBar`；品牌标题 `sidebarBrandTitle`；侧栏底部版本 `sidebarVersion`；顶部目录胶囊 `topChip`；`widgets.py` 的 `make_icon`（默认色改为运行时 `COLORS["muted_fg"]`，支持 `sun` / `moon` 矢量图标）、`BrandMark`、`RingMeter`（轨道 `ring_track`、`accent_for` 解析旧色彩）、`ToggleSwitch`（开 / 关 / 禁用三态轨道与滑块）、`StatCard`（`refresh_theme()`）；`dashboard.py` / `tiers.py` 的档位霓虹色经 `tier_color()` 在浅色下映射为深色可读等价（`#34d399→#0c7a54`、`#38bdf8→#0b7bb0`、`#f59e0b→#a35a00`、`#f43f5e→#c62a4d`），页面新增 `on_theme_changed()` 重建档位徽标 / 统计卡 / 引导步骤。
- **左下角侧栏大幅精简**：移除侧栏底部的「当前模式」卡片、「模型目录」卡片和长版本说明行，只保留一行居中轻量版本号 `sidebar_version_label`（`v0.12.1`，`QLabel#sidebarVersion` + tooltip）；**简单 / 专业模式分段开关移到顶栏**（`mode_label` 徽标 + `mode_btn_simple` / `mode_btn_complex` 胶囊按钮，悬停提示当前模式说明，原 `_quick_mode` 持久化与状态同步逻辑不变，`mode_badge` 保留为 `mode_label` 别名兼容既有测试）；**模型目录版本 / 来源 / 更新时间移到顶栏紧凑胶囊 `catalog_chip`**（`catalog_version_label` + `catalog_source_badge` 显示「内置目录 / Supabase 快照 / GitHub 快照」，完整版本、来源、更新时间与「在线更新」入口提示放在悬停 tooltip；`catalog_updated_label` 保留为隐藏辅助标签供 tooltip 使用）；原有「在线更新」页面信息与入口全部保留可达。

### Changed

- 桌面测试（`tests/test_desktop.py`）无需改动全部通过；`tests/test_theme.py` 新增 14 项离屏用例：令牌键集合一致、暗色外观保持原值、两套主题 QSS 渲染且关键控件规则齐全、WCAG AA 对比度（正文 / 次要文字 / 语义色 / 徽标 / 按钮 / Toast / 危险按钮；浅色正文对比 ≥ 12:1）、浅色档位色映射与 `accent_for`、扫描 `desktop/` 确认无硬编码颜色、`apply_theme` 原地更新 `COLORS` / QSS / QPalette、自绘控件与 `StatCard` 随主题刷新、侧栏精简与顶栏入口（模式 / 目录胶囊 / 主题按钮）、顶栏模式切换持久化、顶栏主题一键切换即时生效 + 写入 `settings.json` + 设置页下拉双向同步 + 引导页步骤条状态、重启后恢复浅色、切主题后重建 Dashboard / 档位页。`tests/lifecycle/test_settings_theme.py` 新增 17 项：`ui.theme` 默认值 / `set_theme` / 持久化重载 / 部分补丁保持 / 非法值（9 种）与 `set_theme` 拒绝 / 未知键与错误节类型 / 损坏文件回退。
- 测试总数增加 31 项；`ruff` / `mypy` / `scripts/check_version.py` 通过。按要求本版**不覆盖**当前 `dist\LocalAIHub.exe`（保持桌面快捷方式指向的 v0.12.0）也不发布 / 提交；v0.12.1 EXE 单独输出到 `dist\release\LocalAIHub-0.12.1.exe` 并用临时 data-dir + `LAH_DISABLE_NETWORK=1` 跑通 `--smoke-test`。
- 更新 `docs/DESKTOP.md`（侧栏精简、顶栏模式 / 目录胶囊 / 主题按钮、外观主题卡片、`tests/test_theme.py`）、`docs/USAGE.md`（外观主题小节）、`docs/USER_GUIDE.md`、`docs/ARCHITECTURE.md`、`docs/DEVELOPMENT.md`、`README.md`。

## [0.12.0] - 2026-12-21

### Added

- **模型目录双源在线更新（Supabase + GitHub）**：新增 `src/local_ai_hub/online_update.py`。保留原有 Supabase PostgREST 源（`public.model_catalog`）；新增 GitHub 目录源 `GitHubCatalogClient`，支持三种模式：仓库 / 分支 / 路径（构造 `raw.githubusercontent.com` 地址）、raw `catalog.json` 直链（`raw_url`，优先）、GitHub latest Release 资产（`release_asset`，从 `/repos/{repo}/releases/latest` 查找同名资产）；解析同一套 catalog schema 并走 `validate_catalog(..., trusted_sources=True)` 校验，返回与 Supabase 相同信封（`version / updated_at / payload / fetched_at / source / source_type: "github" / digest`）。仅允许 `https://` 与 GitHub 主机白名单（`raw.githubusercontent.com / github.com / api.github.com / objects.githubusercontent.com / release-assets.githubusercontent.com`，自定义镜像需 `LAH_ALLOW_CUSTOM_GITHUB=1`），禁止凭据、非 443 端口与 fragment；手动跟随最多 4 次重定向且每跳重新校验目标；响应上限 2 MB；404/403/429 等给出中文可操作报错。
- **优先源 + 回退源 + 离线内置目录**：`settings.json` 新增 `online` 节点（`priority: supabase|github`、`fallback`、`poll_minutes`、`auto_sync`、`github{enabled, repo, branch, path, raw_url, release_asset, timeout_seconds}`、`app_update{auto_check, use_supabase, use_github, repo, table, channel, timeout_seconds}`），`online_update.update_online_config` 严格校验字段（未知字段 / 类型 / 范围报错 `online.…`），`raw_online_config` 支持 `LAH_CATALOG_PRIORITY / LAH_CATALOG_FALLBACK / LAH_CATALOG_POLL_MINUTES / LAH_CATALOG_AUTO_SYNC / LAH_GITHUB_CATALOG_ENABLED / LAH_GITHUB_REPO / LAH_GITHUB_BRANCH / LAH_GITHUB_CATALOG_PATH / LAH_GITHUB_CATALOG_URL / LAH_GITHUB_RELEASE_ASSET / LAH_APP_UPDATE_*` 环境变量覆盖；`effective_auto_sync` 兼容旧 `supabase.auto_sync` 与 `SUPABASE_AUTO_SYNC`。`HubService.sync_catalog(force=False, source=None, trigger="manual")`：`auto` 时按 `[priority]` +（`fallback` 为真时）另一源依次尝试，`updated / up_to_date` 即停，`stale / invalid / error / not_configured` 继续回退，最终按状态优先级给出最优结果并附 `source_type / tried_sources / fallback_used / attempts[]`；全部不可用仍使用内置目录。
- **目录“实时”刷新与定时同步**：`HubService` 启动时按 `online.poll_minutes`（默认 30，0 关闭，1–1440）启动后台轮询线程 `CatalogPoller`（去抖 `min_gap_seconds`、`OperationBusyError` 跳过、失败计数不抛、`run_forever(stop_event)`），`polling_status()` 暴露运行状态与计数；保存在线配置后立即 `_reconfigure_polling()` 热重配，桌面退出 / 服务关闭时 `stop_polling()`；手动「立即同步 / 刷新」始终立即拉取。`supabase_sync.content_digest` 仅对 `categories + models` 做规范化 SHA-256：同版本但内容变化时直接刷新本地 `remote_catalog.json`（`status="updated"`、`content_changed=true`、消息「目录内容已更新（仍为 vX）」），同版本同内容 `up_to_date`；更新后清空匹配 / 扫描 / 档位缓存与推荐列表缓存；`remote_catalog.json` 信封记录 `source_type / digest / changes / applied_at`，`sync_status()` 新增 `catalog_source_type / last_sync / online / priority / fallback / poll_minutes / github / github_configured / online_error / polling`；`reset_remote_catalog` 返回 `catalog_source_type="builtin"`。
- **新版 Supabase API Key 支持**：`supabase_sync.supabase_auth_headers(key, secret=False)` 统一构造 PostgREST 认证头——旧版 JWT `anon / service_role` key 同时发送 `apikey` 与 `Authorization: Bearer`；新版 `sb_public_… / sb_secret_…` 不透明 key 仅发送 `apikey`（Supabase 网关只接受该头）。`scripts/publish_catalog.py` 与新增 `scripts/publish_release.py` 都通过该函数取头，`SUPABASE_SECRET_KEY` / `SUPABASE_SERVICE_ROLE_KEY` / `SERVICE_ROLE_KEY` 均可使用；`scripts/supabase_schema.sql` 保留 `grant all privileges on table public.model_catalog to service_role` 并为 `app_release` 补齐同名授权。
- **软件本体更新（Supabase `app_release` + GitHub Releases）**：新增 `src/local_ai_hub/app_update.py`。`SupabaseReleaseClient` 只读 `public.app_release`（`id=eq.<channel>&enabled=eq.true`，256 KB 上限，401/403 提示 publishable/anon key 与 RLS，404 提示执行最新 `supabase_schema.sql`，拒绝重定向）；`fetch_github_release(repo)` 调 `/repos/{repo}/releases/latest` 解析 latest tag → 版本、Release 说明（≤12000 字）、`.exe` 资产（优先 `LocalAIHub.exe`，否则首个 `.exe`）、大小、SHA-256（依次取 asset `digest: sha256:…`、`<exe>.sha256` / `sha256sums(.txt)` / `sha256sum.txt` 伴随资产、Release notes 中的 64 位十六进制）、release 页面。`check_app_update(paths, sources=None)` 同时查询启用两源，`parse_version / compare_versions / is_newer_version` 支持 `v0.12.0`、`0.12`、`-beta.1 / rc1 / alpha` 等（正式版高于同号预发布），**本地版本高于或等于远端均不算可更新**；按版本最高者作为 `latest`，返回 `checked_at / current_version / update_available / latest{version, source, source_label, title, notes, published_at, release_url, download_url, downloadable, download_error, asset_name, size_bytes, sha256, sha256_provided, sha256_source, prerelease, tag, comparison} / best_version / message / sources[] / errors[] / config_error`，写入 `<data_dir>/app_update_state.json`；`app_update_status()` 读取状态并按当前运行版本重算比较结果，附 `last_download / install_plan / state_file`。
- **受校验的更新下载与安全安装**：`validate_download_url` 仅允许 `https://`、默认 443、无凭据、主机属于 GitHub 下载域或 `*.supabase.co`（自定义镜像需 `LAH_ALLOW_CUSTOM_UPDATE_HOST=1`）；`download_app_update` 流式下载到 `<data_dir>/updates`（`safe_download_filename` 仅允许 `[A-Za-z0-9._+-]` 与 `.exe/.msi/.zip/.7z`，拒绝路径穿越），手动跟随 ≤5 次重定向且每跳重新校验，大小上限 300 MB（`content-length` 预判 + 累计计数），临时 `.part` 写入，异常或 SHA-256 不匹配时删除 `.part` 且不触碰已有文件；远端提供 SHA-256 时强制校验（`sha256_status: "verified"`），未提供标注 `"missing"`；已存在且校验通过的文件直接复用（`reused: true`）。`install_app_update` 必须 `confirm=True`；无远端 SHA-256 时必须额外 `allow_unverified=True`；安装前重算文件 SHA-256；非 Windows 打包版返回 `status="manual"` 与替换指引（`build_install_plan` 的 `instructions`）；Windows 打包版仅在 `<updates>/apply_update.bat` 生成替换脚本（等待退出、备份 `.bak`、最多 30 次重试 `copy /Y`、成功 `start` 并自删、失败回滚 `.bak`），由用户确认后通过 `cmd.exe /c` 以 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` 启动，**不会静默覆盖正在运行的 EXE**。
- **REST / CLI / MCP 四端同步**：REST 新增 `POST /api/v1/catalog/test`、`PUT /api/v1/settings/online`、`GET /api/v1/app-update/status`、`POST /api/v1/app-update/check`、`POST /api/v1/app-update/download`、`POST /api/v1/app-update/install`；`POST /api/v1/catalog/sync` 支持 query `force` 与可选 body `{force, source}`；`SyncResponse / SettingsResponse / RemoteCatalogResetResponse` 扩展字段，`AppUpdateError / OnlineUpdateError` → HTTP 422。CLI：`sync --source auto|supabase|github`、`catalog status|sync|test`、新增 `update status|check|download|install`（`--confirm`、`--allow-unverified`、`--no-launch`、`--output`、`--json`）。MCP：新增 7 个工具（只读 `get_online_update_status / test_catalog_source / check_app_update`；写 `sync_catalog_now / update_online_settings / download_app_update / install_app_update`，`install_app_update` 必填 `confirm` 且受 `mcp_write_access` 门控），内置工具共 **93 个 = 42 只读 + 51 写**。`lifecycle_bridge.build_lifecycle_container(core_paths, hub=None)` 可注入共享 `HubService`，`dashboard()` 增加 `app_update` 状态块。
- **桌面端**：`desktop/pages/sync.py` 重写扩展——新增「在线更新来源与定时同步」卡片（优先源 / 回退开关 / 轮询分钟 / GitHub 启用、仓库、分支、路径、raw 直链、Release 资产名、保存配置、测试 Supabase 连接、测试 GitHub 连接），同步动作支持选择「自动 / 仅 Supabase / 仅 GitHub」，状态卡展示当前目录来源与类型、优先源 / 回退、定时轮询运行状态、GitHub 目录源、最近同步与 `changes` 变更摘要，新增「软件本体更新」卡片（当前版本、最新可用版本、来源、发布时间、下载大小、SHA-256 状态、更新说明、「检查软件更新」「下载更新」「安装并重启」「打开 Release 页面」「打开保存位置」，安装需确认、未校验包需二次确认）；`MainWindow` 在顶栏下方新增可关闭的更新横幅（发现新版本时显示「查看更新 / 忽略」，点击跳转在线更新页），`start_startup_refresh()` 触发非阻塞启动检查（受 `online.app_update.auto_check` 控制，失败静默绝不阻塞启动），`closeEvent` 停止轮询线程；设置页「关于」卡片新增「检查软件更新」「前往「在线更新」页」与状态标签。
- **发布工具**：新增 `scripts/publish_release.py`（`--version / --title / --notes / --notes-file / --download-url / --sha256 / --exe / --asset-name / --release-url / --prerelease / --disabled / --table / --id / --dry-run / --force`），默认版本取 `APP_VERSION`，`--exe` 自动计算大小与 SHA-256，默认拒绝降级发布，`follow_redirects=False` 拒绝 3xx，错误不打印完整 key；`scripts/supabase_schema.sql` 新增 `public.app_release` 表（`id text pk default 'latest'`、`version / title / notes / download_url / sha256 / size_bytes / asset_name / release_url / prerelease / published_at / enabled / created_at / updated_at`）、幂等 `add column if not exists`、RLS（`anon/authenticated` 仅 `SELECT enabled = true`，`revoke all` + `grant select` + `grant all privileges … to service_role`）与 `updated_at` trigger。

### Changed

- **Supabase 目录同步细节**：`apply_snapshot` 返回新增 `source_type / digest / content_changed`，同版本但内容不同不再判定 `up_to_date` 而是刷新（`force=True` 语义保留）；`remote_catalog.json` 信封补充 `source_type / digest / changes / applied_at`；`SupabaseCatalogClient` 请求头改用 `supabase_auth_headers`；`sync_status` 的 `last_sync` 增补 `source_type / digest / changes / applied_at`。
- **生命周期 MCP 工具注册**：`lifecycle/services/tools.py` 末尾接入 `register_online_tools(self)`（该文件被 `ruff format` 整体重排，纯格式变化无语义改动，目录本身在 ruff extend-exclude 中）。

### Tests

- 新增 `tests/test_online_update.py`（47 项）：GitHub 目录源三种模式（仓库/分支/路径、raw 直链、Release 资产）与主机/协议/重定向/白名单/大小上限/HTTP 与 payload 错误、`update_online_config` / `resolve_online_config` / 环境变量覆盖 / `effective_auto_sync` 优先级、`content_digest` 与 `supabase_auth_headers` 新旧 key、`CatalogPoller` 去抖 / 忙跳过 / 错误计数 / 停止、`probe_supabase_catalog` 与 `probe_github_catalog`、服务层双源优先/回退/关闭回退/双向回退/显式源/同版本内容刷新/恢复内置目录/轮询热重配/后台轮询与启动同步、REST `settings/online` + `catalog/test` + `catalog/sync`、CLI `catalog status|test|sync --source`、MCP 7 个新工具注册数量（93 = 42+51）与写门控。
- 新增 `tests/test_app_update.py`（32 项）：版本解析 / 比较 / 预发布排序 / 本地更高不可更新、SHA-256 规范化、下载 URL 与安全文件名、`SupabaseReleaseClient`（请求参数、headers、401/403/404/重定向/超限/空结果）、GitHub Release 解析（asset digest、`.sha256` 伴随文件、Release notes 哈希、无 exe、草稿、限流/404/重定向）、双源检查选最高版本与单源失败/全禁用/配置错误、`build_install_plan`、`download_app_update`（校验成功 / 复用 / SHA 不匹配清理 `.part` / 无 SHA 标未校验 / 拒绝 http 与非法主机 / 重定向与循环 / 404/500 / 大小上限 / 自定义输出目录）、`install_app_update`（必须 confirm、无 SHA 需 allow_unverified、文件被篡改拒绝、非打包版返回 manual、Windows 打包版仅生成并调度 `apply_update.bat` 不覆盖当前 EXE、启动失败报错）、`build_apply_script` 转义、服务层 / REST `/api/v1/app-update/*` / CLI `update status|check|download|install`。
- 新增 `tests/test_publish_release.py`（8 项）：`build_record` 校验与规范化、干跑输出、缺少 URL/key 退出码、`sb_secret_…` 仅 `apikey` 头 / 旧 JWT 附带 `Authorization`、拒绝降级与 `--force`、重定向与 HTTP 错误脱敏。
- 更新 `tests/test_desktop.py`：新增 4 个离屏用例（在线更新页来源配置保存 / 状态回填 / 连接测试 / 指定来源同步 / 变更摘要格式化；软件本体更新卡片检查 / 下载 / 打开页面与目录 / 安装确认与未校验二次确认 / 错误路径；主窗口更新横幅与启动非阻塞检查 / 失败静默 / 忽略与再次显示；设置页「检查软件更新」入口与跳转）。`tests/conftest.py` 额外隔离 `LAH_CATALOG_* / LAH_GITHUB_* / LAH_APP_UPDATE_* / LAH_ALLOW_CUSTOM_GITHUB / LAH_ALLOW_CUSTOM_UPDATE_HOST / SUPABASE_SECRET_KEY / SUPABASE_SERVICE_ROLE_KEY` 环境变量。
- 全量 pytest / ruff / mypy / `scripts/check_version.py` 通过；重建 `dist\LocalAIHub.exe`（0.12.0）、刷新桌面快捷方式并通过 `--smoke-test`。

### Docs

- 更新 `docs/SUPABASE.md`（双源目录与 `online` 配置、`app_release` 建表与发布、`publish_release.py`、新版 Supabase `sb_public_… / sb_secret_…` key 说明与 `grant all privileges … to service_role` 说明、排错表）、`docs/MCP.md`（93 工具与 7 个新工具）、`docs/DESKTOP.md`（在线更新页双源 + 软件更新卡片、更新横幅、设置页入口）、`docs/ARCHITECTURE.md`（`online_update.py` / `app_update.py` 模块与数据流）、`docs/USER_GUIDE.md`、`README.md`。

## [0.11.3] - 2026-12-21

### Added

- **AI 漫剧「先建后选」：新建项目 = 一键创建空白项目**：桌面项目库主按钮「新建项目」不再弹出表单，直接创建「未命名漫剧」（1 个空白剧集、尚未选题材、无角色/资产/分镜）并进入详情；原弹窗保留为次要入口「从模板新建」（标题 / 题材 / 项目模板 / 梗概一次性生成分镜）。`DramaService.create_project` 在无 `genre` / `template_id` / `premise`（或显式 `blank: true` / `mode: "blank" | "empty"`）时走空白项目路径：`genre` 保留为空串、`needs_genre: true`、附带 `setup_hint`「尚未选择题材，可在这里选题材并生成分镜」；`normalize_project` 仅在缺少 `genre` 键或为 `None` 时回落默认题材，显式空串保持「未选题材」。
- **项目详情新增「项目设定 / 题材与分镜」区**：可随时在内置 / 自定义题材下拉框选题材（带「名 · 内置/自定义」徽标与简介 / 角色 / 资产 / 场景 / 镜头 / 风格包 / 标签信息）、选风格包（默认「沿用题材默认风格包」）、填写或修改梗概、选择生成方式（`replace` 覆盖并重新生成分镜 / `fill` 仅补全空剧集），点「**应用题材并生成分镜**」；已有分镜且选择覆盖时先弹确认框（展示将替换的镜头数，取消不改数据）；空库 / 待选题材项目卡片显示「待选题材」琥珀徽标与「尚未选择题材」占位，概览与卡片展示中文题材名 + 内置/自定义来源徽标。`DramaPage` 新增可编程入口 `quick_create_blank_project / apply_selected_genre / apply_genre / open_create_genre / open_edit_genre / open_edit_genre_by_id / save_custom_genre / save_genre_as_custom / delete_selected_genre / delete_custom_genre`。
- **服务层 `apply_genre`**：`DramaService.apply_genre(project_id, payload | genre=, premise=, style_pack=, mode=)` 返回 `{"project", "applied"}`（`mode / genre / genre_name / genre_source / style_pack / premise / title / episodes / scenes / shots / scenes_generated / shots_generated / episodes_touched / filled_episodes / characters_added / characters_kept / assets_added / assets_kept / replaced_existing / preserved / note`）。`replace`（别名 `regenerate / overwrite / rebuild / full`）重建每集分镜（多集场次标题带「（第 N 集）」前缀）；`fill`（别名 `empty / append / keep`）只补空剧集的场景 / 镜头，已有分镜原样保留。始终保留项目标题、备注、梗概（仅在传入 `premise` 时更新）、已有角色与资产（含 id、定稿状态、引用）与剧集 id/标题，按名称补齐缺失的题材角色 / 资产；首次选题或切换题材且未指定风格包时采用题材默认风格包。题材为空（且项目也无题材）→ 400，未知题材 / 风格包 → 404，未知 `mode` → 400；`apply_prompt_defaults` 自动补提示词并标记 `pipeline.script` 为 done。空白项目直接「继续制作」时，`_stage_script` 模板回退会把实际题材写回 `project.genre` 与 `template_id=genre:<id>`。
- **内置题材库从 8 个扩充到 26 个**（`drama/data/genres.json`，原 8 个顺序与 id 不变，默认题材仍为 `urban-reversal`）：新增 18 个主流短剧题材——重生复仇 `rebirth-revenge`、战神归来 `war-god-returns`、霸总甜宠 `ceo-sweet`、神医鉴宝 `miracle-doctor`、玄幻修仙 `xuanhuan-cultivation`、历史穿越 `history-transmigration`、规则怪谈 `rule-horror`、赛博朋克 `cyberpunk`、民国谍战 `republican-spy`、宫斗宅斗 `palace-intrigue`、萌宝日常 `cute-kids`、乡村致富 `rural-wealth`、电竞热血 `esports-passion`、武侠江湖 `wuxia-jianghu`、刑侦悬疑 `criminal-investigation`、末日囤货 `apocalypse-hoard`、年代烟火 `era-slice-of-life`、灵异直播 `paranormal-livestream`。每个题材都有 3 角色（含主角）/ 3 资产 / 2 场景 × 3 镜头（共 6 镜）的完整骨架，白模动作 id 全部合法，均通过 `build_storyboard` / `build_project_payload` 与提示词默认值校验。
- **自定义题材 CRUD（持久化到用户数据目录 `drama/templates/user_pack.json`）**：`TemplateLibrary` 新增 `create_genre / update_genre / delete_genre / save_genre_as_custom / find_genre_by_name / genre_source` 与 `_generic_story` 通用骨架。字段：名称（1-40 字，去重）、简介、标签（列表或逗号 / 顿号分隔）、风格包（省略则沿用基础题材或默认 `cinematic-real`）、一句话梗概 / 详细梗概 / 开篇钩子，以及可选 `base_genre`（基于任一内置 / 自定义题材复制角色、资产、场景、镜头骨架）；不选基础模板时自动生成 3 角色 / 3 资产 / 2 场 6 镜通用骨架（不写空壳）。**内置题材不可修改 / 删除**（`DramaStateError` → 409），可「另存为自定义」（默认名「原名（自定义）」，重名自动加序号）；用户模板文件 / 导入包中与内置同 id 的题材条目一律跳过，即使 `overwrite=true` 也不会覆盖内置；`list_kind("genres") / get("genres", id)` 注入 `source`（`builtin` / `custom` / `imported`）、`source_label`（内置 / 自定义 / 导入）、`builtin`、`editable` 徽标字段。桌面「项目设定」区提供「＋ 自定义题材」「编辑 / 另存为自定义」「删除自定义题材」与 `GenreDialog`（新建 / 编辑 / 另存为），内置题材点编辑时先确认「另存为自定义并编辑」；模板库卡片显示内置 / 自定义计数与自定义题材列表（编辑 / 删除）。
- **模板包导入导出涵盖自定义题材**：`export_pack(kinds=["genres"], ids=[...])` 原样导出自定义题材；导入到新数据目录时内置题材自动跳过、自定义题材保留 `source=custom`（外部无 `source` 的记为 `imported` 徽标「导入」）。

### Changed

- **REST（`/api/drama/*` 43 → 50 个端点）**：新增 `GET /drama/genres`（返回 `{genres, count, builtin_count, custom_count, builtin, custom}`）、`POST /drama/genres`（body 可空 → 400）、`GET / PATCH / DELETE /drama/genres/{genre_id}`（内置改 / 删 → 409，未知 → 404）、`POST /drama/genres/{genre_id}/save-as`、`POST /drama/projects/{project_id}/apply-genre`（body：`genre` / `premise` / `style_pack` / `mode`）。`GET /drama/templates`、`POST /drama/projects`、`GET /drama/projects` 摘要同步新字段（`needs_genre / has_genre / genre_name / genre_source / setup_hint`）。
- **CLI `local-ai-hub drama`（15 → 21 个 action）**：新增 `genres [--kind builtin|custom]`、`genre-create --name [--description --tags --style-pack --base-genre --premise --synopsis --opening-hook]`、`genre-update <id> [...]`、`genre-delete <id>`、`genre-save-as <id> [--name]`、`apply-genre <项目 id> --genre <id> [--premise --style-pack --mode replace|fill]`；`create` 无题材时提示用 `apply-genre` 选题材；`list` 显示中文题材名或「未选题材」。
- **MCP（漫剧工具 19 → 26 个；内置工具共 86 个 = 39 只读 + 47 写）**：新增只读 `list_drama_genres`、`get_drama_genre`；新增写工具 `apply_drama_genre`（`project_id*`、`genre*`、`premise`、`style_pack`、`mode: replace|fill`）、`create_drama_genre`（`name*`、`description`、`tags`、`style_pack`、`base_genre`、`premise`、`synopsis`、`opening_hook`）、`update_drama_genre`（`genre_id*` + 待改字段）、`delete_drama_genre`（`genre_id*`）、`save_drama_genre_as_custom`（`genre_id*`、`name`）；全部写工具受 `mcp_write_access` 门控；`create_drama_project({})` 描述更新为直接建空白项目。
- **桌面模板库**：`_render_templates` 新增「＋ 自定义题材」、内置 / 自定义计数与自定义题材列表（编辑 / 删除）。
- **测试**：`tests/test_drama_templates.py` 新增 7 个用例（18 个新内置题材非空且有镜头、从零自定义题材通用骨架与重载持久化、基于模板复制骨架与参数校验、编辑 / 删除 / 内置保护、另存为自定义重名处理、用户包不可覆盖内置、模板包导出导入涵盖自定义题材且不覆盖内置）；`tests/test_drama_api_cli_mcp.py` 新增 6 个用例（服务层先建后选 + apply_genre fill/replace/切换保留标题备注角色 id 与定稿 + 多集编号 + 错误分支、跨实例持久化自定义题材 CRUD、REST genres 全套与 apply-genre 与模板包、CLI genres/genre-create/genre-update/genre-save-as/genre-delete/apply-genre、MCP 读 / 写工具与门控）；`tests/test_drama_desktop.py` 新增 3 个用例并更新 2 个旧用例（一键空白项目 → 详情提示 → 选题材应用、覆盖确认与仅补全空项与保留资产、自定义题材对话框 / 从零 / 基于模板 / 编辑 / 删除 / 持久化重载）。全量 pytest / ruff / mypy / check_version 通过；重建 `dist\LocalAIHub.exe`（0.11.3）、刷新桌面快捷方式并通过 `--smoke-test`。
- **文档**：更新 `docs/DRAMA.md`（先建后选、apply_genre、自定义题材、REST/CLI/MCP 示例）、`docs/MCP.md`（86 工具与 7 个新漫剧工具）、`docs/DESKTOP.md`、`docs/USER_GUIDE.md`、`docs/drama-architecture.md`、`README.md`。

## [0.11.2] - 2026-12-21

### Changed

- **AI 漫剧「新建项目」不再阻塞**：桌面「新建 AI 漫剧项目」弹窗移除必填的「集数」字段，标题改为可留空（placeholder「留空自动用『未命名漫剧』」），保留题材 / 项目模板 / 梗概快捷选择，打开即可直接点「创建项目」；弹窗底部提示「集数默认 1 集，标题、题材、梗概、备注与剧集都可在项目详情中随时修改」。
- **`DramaService.create_project` 宽容化**：`{}` 即可创建；空白标题回落稳定默认名「未命名漫剧」（选了自带标题的项目模板时保留模板标题）；`episodes` 缺失 / `None` / 空串 / 非数字 / `0` / 负数 / 布尔统一按 1 集，字符串数字（如 `"2"`）可识别，上限 12 集。返回的项目副本与 `list_projects()` 摘要附带 `editable: true`、`edit_hint`（不落盘），摘要另含 `can_add_episode / can_remove_episode`。`update_project` 支持 `premise` 作为 `logline + synopsis` 别名，标题 / 题材清空回落默认值，并同步 `genre:*` 模板标记。
- **REST / CLI / MCP 兼容**：`POST /api/drama/projects` 可省略请求体或传 `{}`，旧 `episodes` 参数语义不变；CLI `drama create` 不再强制 `--title`，`--episodes` 说明更新为可选（缺省 / 0 / 负数按 1 集），非 JSON 输出附「可随时修改」提示；MCP `create_drama_project` 描述同步（title / episodes 均可选）。

### Added

- **AI 漫剧项目信息随时编辑（桌面）**：项目概览右上角「编辑信息」打开 `EditProjectDialog`（标题 / 题材 / 梗概 / 备注），保存走 `DramaService.update_project`（对应 `PATCH /api/drama/projects/{id}`），页面即时刷新并提示；概览额外展示集数徽标、备注与可编辑提示。
- **AI 漫剧剧集管理（桌面）**：分镜看板剧集下拉框（单集时也显示）旁新增「＋ 新增一集」「编辑本集」「删除本集」：
  - `EpisodeDialog` 新增时选择场景 / 镜头来源：默认「复用题材模板（自动生成场景与镜头）」、可选「复用上一集分镜（副本，镜头 id 全新、阶段状态清空）」或「空剧集」；保存后自动选中新集，可直接「继续制作」，不会成为空壳。
  - 「编辑本集」修改集标题（留空回落「第 N 集」）与概要（`update_episode` / `PATCH .../episodes/{id}`）。
  - 「删除本集」弹出确认框（展示将移除的场次 / 镜头数），单集时给出「项目至少保留 1 集」提示且不执行删除；删除后重新编号并自动选中剩余第一集；取消确认不删除。
  - 切换剧集、刷新 / 继续制作之后保留当前选中的剧集；看板按当前集展示（多集时标题注明「共 N 集」），空集显示引导文案。
- **服务层剧集能力增强**：`add_episode` 支持 `scenes_source: "genre" | "copy" | "empty"`、`copy_from`（剧集 id / `previous` / `first`）与显式 `scenes`；返回值附 `generation{source,scenes,shots}` 说明来源与生成数量。`remove_episode` 在仅剩 1 集时抛出 `DramaStateError`（REST 409，中文提示）。`normalize_project` 保证「项目至少 1 集」：缺少 / 空 `episodes` 的旧项目包导入后自动补一集默认空集，空白标题回落「未命名漫剧」。
- **测试**：`tests/test_drama_api_cli_mcp.py` 新增 7 个用例（服务层宽容创建、REST 无请求体 / 0 / 负数 / 旧参数创建与项目编辑、REST 剧集新增/副本/空集/重命名/删除/最后一集 409/继续制作、旧项目包兼容、CLI 无 `--title` 与旧 `--episodes` 兼容、MCP 宽容创建）；`tests/test_drama_desktop.py` 新增 5 个用例（新建弹窗无必填字段、空白标题无集数创建、编辑项目弹窗与保存、剧集弹窗、单集入口 / 新增 / 复用 / 切换 / 刷新保留 / 重命名 / 删除确认与取消 / 最后一集提示 / 新集继续制作）。
- **文档**：更新 `docs/DRAMA.md`（新建不阻塞、项目与剧集编辑、CLI/REST 示例）、`README.md`、`docs/DESKTOP.md`、`docs/USER_GUIDE.md`、`docs/drama-architecture.md`。

## [0.11.1] - 2026-12-21

### Fixed

- **首启向导「用途与档位」步骤卡片语义误导**：旧版用途卡把 `✓ / ○` 当作「必需 / 可选」并以灰色显示（`required / optional`），工具行只显示灰色原始 `tool_id`（`ollama` / `comfyui` / `ffmpeg` / `python`），服务端 `purposes()` 也不返回检测态；用户看到大量 `○` 误以为「本机都没检测到」，也看不到已有资产会被复用。现改为**真实检测状态**：
  - **组件徽标**（`_component_badge`）按本机检测与档位计算：`✓ 标题 · 本机已就绪（复用本机）`（本机已有该类模型，绿色）/ `✓ 标题 · 本机已安装（复用本机）`（工具型组件如 Blender，绿色）/ `↓ 标题 · 待一键部署`（青色，tooltip 含模型名、体积、适配理由）/ `! 标题 · 未安装（可选）` 或 `! 标题 · 需手动安装`（琥珀色，tooltip 含安装命令 / 官网）/ `! 标题 · 暂无可用方案` / `? 标题 · 待检测`（灰色，仅未检测时使用）。不再用 `○` 表示任何状态；`（可选）` 只作后缀标注，与「是否检测到」无关。
  - **工具徽标**（`_tool_badge`）：`✓ comfyui 已检测`（绿色，tooltip 显示名称 / 版本 / 本机路径）、`! ollama 未安装`（琥珀色，tooltip 显示详情、安装命令、官网）、`! git 有告警`、`? xxx 未检测`。
  - **用途步骤顶部新增「本机检测」图例卡**（`_purpose_legend_card`）：显示「模型类 X 类已就绪（N 项 · 体积）· 工具 a/b 就绪」，列出未安装工具并说明「不会影响已有模型的复用；缺少的工具会在安装步骤给出安装指引」；已选用途聚合后直接提示 `✓ 将复用本机已有 N 项，无需下载` / `↓ 待一键部署 M 项`；右侧 **「重新检测本机」** 按钮（`_recheck_machine` → `_load(force_detect=True)`）刷新后 toast 汇总「检测完成：模型类 X 类已就绪 · 工具 a/b 就绪；未安装：…」。图例行解释 `✓ 本机已就绪 / 已安装（直接复用，不下载）· ↓ 待一键部署（安装时自动下载）· ! 未安装或需手动处理 · （可选）= 非必需项`。
  - **用途卡内汇总行**（`_purpose_summary`）：`本机已就绪 x/y 项 · 将复用本机已有 n 项，无需下载 · 待一键部署 d 项（约 size）· 未安装工具：…`。

### Added

- **服务端检测态富化（向后兼容旧字段）**：
  - `OnboardingService.detect_summary(detected=None)`：返回 `detected_at`、`models_categories` / `models_categories_ready`、`models_count`、`models_size_gb`、`tools_ready` / `tools_total`、`missing_tools`（含 `id / name / status / detail / install`）、`tool_status`。
  - `OnboardingService.purposes()` 每个用途在保留旧字段（`id / name / icon / tagline / description / entry / extra_entries / tools / components / selected`）基础上新增：`tool_status`（每工具 `status / ready / detected / name / path / version / detail / install`）、富化后的 `components`（旧字段 `id / title / required` + `status`（`ready` / `ready_tool` / `deploy` / `manual` / `missing_tool` / `unavailable`）、`ready`、`reuse`、`reuse_name`、`state_label`、`detail`、`install`、`tool_id`、`category`、`size_gb`、`model_name` / `model_id`、`fit` / `fit_label` / `compat_status`）、`reuse_count`、`deploy_count`、`manual_count`、`summary{components_total, components_ready, reuse_count, deploy_count, manual_count, download_gb, tools_total, tools_ready, missing_tools, ready_titles, pending_titles}`。`reuse` 档不产生 `deploy`（本机无该类模型时标 `unavailable` / `manual`）。
  - `OnboardingService.plan()` 顶层新增 `detection`（同 `detect_summary()`）；`GET /api/onboarding/purposes` 响应新增 `detection` 字段（`/api/onboarding/plan` 的 `purposes` 字段自动带富化结果）。
  - 本机已有模型/工具（例如已安装 ComfyUI / FFmpeg / Python 与本地 GGUF）直接标「本机已就绪（复用本机）」，缺少 Ollama 仅标「! ollama 未安装」，不阻塞文本模型复用 GGUF（选用本机本地模型时推荐清单不再要求 Ollama 运行时）。

### Tests

- 桌面（`tests/test_onboarding_desktop.py`，15 passed）：fixture 富化（`tool_status` / 组件状态 / `summary` / `plan.detection`）并新增 `test_purpose_cards_show_real_detection_states`、`test_purpose_step_recheck_button_refreshes_detection`、`test_purpose_badges_fallback_use_live_detection_not_required_flag`、`test_real_service_purpose_cards_with_local_gguf_and_missing_ollama`（真实服务 + 真检测结构：GGUF 标「本机已就绪（复用本机）」、缺 Ollama 标「未安装」、图例显示「工具 3/4 就绪」「未安装工具：ollama」「将复用本机已有 1 项，无需下载」）。
- 服务（`tests/lifecycle/test_onboarding_service_v2.py`）：`test_purposes_report_real_detection_state`、`test_detect_summary_reports_models_and_tools`、`test_plan_carries_detection_and_enriched_purposes`（含缺 Ollama 不影响文本复用 GGUF、`reuse` 档无 `deploy`）。
- API（`tests/lifecycle/test_onboarding_api_v2.py`）：`test_purposes_endpoint_exposes_detection_state`（`GET /purposes` 的 `detection`、组件状态、工具 `tool_status` 路径与安装命令；`POST /purposes` 后 `GET /plan` 带 `detection` 与富化 `purposes`）。
- 引导相关 9 个测试文件汇总：122 passed（含以上新增）。
- 版本号升至 0.11.1（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 三处一致，`scripts/check_version.py` 输出「版本一致: 0.11.1」）。

## [0.11.0] - 2026-12-21

### Added

- **首启向导 Onboarding 2.0（用途 + 档位问答与推荐）**：
  - **用途多选（7 项）**：`drama` AI 漫剧全套、`text_code` 文本对话与编程、`image` 图像生成与编辑、`video` 视频生成、`audio` 配音与字幕、`3d` 3D 生成、`light` 轻量体验（低配友好）；组件按所选用途合并去重，必选项合并。
  - **模型档位单选（5 档）**：`reuse` 仅复用本机已有（不下载）、`light` 轻量省资源（≤ 8 GB）、`balanced` 均衡推荐（默认）、`high` 高性能、`max` 极致榨干；向导按本机显存 / 内存给出推荐档位与含具体数值的理由，也可选择「跟随推荐（自动）」。
  - **推荐清单分组**：模型（组件标题 / 选中模型 / 体积 / fit 徽标 / 兼容状态徽标 `supported`·`degraded`·`unsupported`·`local` / 理由与警告 / 替代方案，可调整或跳过）、工具（已安装路径版本或缺失项 + 安装命令 / 官网 / 需管理员提示）、依赖（运行时 / Python 约束 / 驱动等）、复用项（本机已有模型与工具）、跳过项；顶部汇总下载体积、预计耗时、目标盘剩余空间、显存 / 内存与兼容总徽标。
  - **计划保存 / 导出 / 导入 / 恢复**：`save_plan()` 落盘 `<data_dir>/onboarding_plan.json` 并记录 `plan_saved_at`；`export_plan()` 返回同结构导出对象（不落盘）；`import_plan()` 校验并写回用途 / 档位 / 选择（走同一套过期部署取消逻辑）；`restore_plan()` 恢复最近保存的计划。
  - **一键安装编排**：前置工具检查 → 模型 / 组件部署 → 后置验证；实时状态 / 阶段名 / 最近日志 / 失败原因与修复建议，支持单项重试、暂停与取消；手动工具按「检测 + 安装指引 + 重新检测」闭环处理（平台不自动替用户安装 Git / ffmpeg / Python / 显卡驱动等系统级工具）。
  - **完成页立即使用直达入口与 `next_steps`**：按用途直达 AI 漫剧 / 工作台 / 模型库 / 编程接入 / MCP / 外部工具 / 智能管家，完成时刷新模型登记；未全部就绪时可「跳过未完成项，仍然完成」（强制完成）。
  - **REST / CLI / MCP 同步**：REST 新增 `/api/onboarding/purposes`、`/tier`、`/plan/save`、`/plan/export`、`/plan/import`、`/plan/restore`、`/deploy/cancel`、`/deploy/pause`、`/tools/recheck`、`/verify`；CLI `onboard` 新增 `purposes`、`tier`、`save / export / import / restore`、`recheck`、`verify`、`cancel / pause`、`complete --force`（`--route / --purposes / --tier / --out / --in / --tool / --component` 等参数，`--json` 全支持）；MCP 新增 `set_onboarding_preferences`、`get_onboarding_plan`、`verify_onboarding`、`recheck_onboarding_tools`、`complete_onboarding`，`deploy_onboarding_route` 追加可选 `component_id` 单行重试参数。

### Changed

- `ONBOARDING_STEPS` 6 步标题 / 语义更新：`welcome` 硬件体检 → `detect` 本机检测 → `purpose` 用途与档位 → `plan` 推荐清单 → `install` 一键安装 → `finish` 开始使用（步骤索引 0..5 与旧版一致）。
- `complete()` 默认做就绪校验：必选且未跳过的组件需已安装或部署成功；存在未就绪项时列出标题与原因并拒绝完成；`force=True` 跳过校验强制完成并写入 `completed_forced`。
- 切换用途 / 档位幂等重算：同值不重置 `choices`、不重复取消；变化时清空旧组件选择，取消不再匹配的进行中 / 已暂停部署（已成功项保留但从引导列表移除），且不自动提交新部署（仅显式 `deploy()` 才提交）。
- `reuse` 档不下载：只复用本机已有模型；本机未发现该品类模型时标 `unavailable`，并提示可切换档位下载推荐模型。

### Fixed

- `complete` 不再跳过部署成败校验：必选组件未就绪时阻塞完成并给出中文原因，而不是默认放行。
- 失败项补齐单项重试入口（`deploy(component_id=...)`）；已成功的项绝不重跑，单行重试只针对该组件。
- 切换路线 / 用途 / 档位时取消过期部署，旧任务不再残留为 `queued` / `running` / `paused`。

### Compatibility

- 旧 `route` / `plan` / `deploy` / `complete` 调用与旧 `onboarding.json`（缺新字段）兼容读取：`purposes` / `tier` / `tier_auto` / `plan_saved_at` / `plan_snapshot` 缺省取默认值；旧状态文件可继续使用。
- 旧 REST 端点（`state / status / summary / guide / report / routes / plan / deployments` 与 `start / step / route / choice / skip / complete / reset / deploy`）语义保留；旧 CLI 子命令与旧 MCP 引导工具名保留。

- 版本号升至 0.11.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 三处一致，`scripts/check_version.py` 校验通过）。

## [0.10.0] - 2026-12-21

### Added

- **AI 漫剧创作系统（项目级端到端流水线，`local_ai_hub.drama`）**：新增 `drama/` 子包——`models.py`（纯 JSON 数据模型：项目 → 剧集 → 场次 → 镜头 / 角色 / 资产 / 任务 / 日志；八阶段常量、中文校验与归一化、id 生成、镜头状态推导、项目进度与摘要；默认超分 `SeedVR2 7B(int8)` 960×540→1920×1080、默认风格与角色拍板策略）、`store.py`（原子持久化 `<data_dir>/drama/projects|tasks|logs|templates|adapters.json`，RLock、损坏容错）、`service.py`（统一门面 `DramaService` = `container.drama`，被 REST / CLI / MCP / 桌面共用：项目 CRUD、导入导出、剧集/场次/镜头/角色/资产管理、角色与资产拍板、应用风格包、重生成提示词/分镜、`continue_project` / `run_shot` / `rerun_failed`、任务与日志、进度与成片清单）、`pipeline.py`（固定八阶段：`script` 剧本/分镜 → `assets` 角色与场景资产 → `whitebox` 白模预演（带动作）→ `keyframe` 镜头出图 → `video` 图生视频 → `voice` 配音/音效 → `upscale` 超分 → `compose` 合成导出；前 3 个为项目级、后 5 个为镜头级；断点续跑跳过已完成阶段，`force` 重跑；失败隔离，`rerun_failed` 只重跑失败镜头；幂等键命中 `queued/running/succeeded/partial` 回放任务并带 `idempotent_replay=true`；任务进度/阶段结果实时落盘，项目日志 JSONL；未接入真实服务时生成明确标注 `simulated: true / provider: placeholder` 的占位预览（深色 SVG 卡片、视频/配音/超分计划 JSON、SRT 字幕与成片清单），绝不伪造成功）、`providers.py`（`ProviderRegistry`：真实能力探测，尊重 `LAH_DISABLE_NETWORK`，不启动/杀死进程、不下模型；`override` / `clear_override` 注入测试适配器；`register_adapter` 持久化自定义适配器）、`adapters.py`（真实适配器：`OpenAICompatibleTextProvider` 文本分镜生成、失败时回退内置题材模板并给出 warning；`ComfyUIWorkflowProvider` 按模板包中的 ComfyUI API 工作流 + 占位符出图/图生视频/白模/超分；`OpenAITTSProvider` `/audio/speech` 配音；`FFmpegComposeProvider` 全部镜头有真实视频且检测到 ffmpeg 时合成成片，否则降级为成片清单预览）。
- **可直接用的模板与提示词生态**：新增 `drama/templates.py`（`TemplateLibrary`：7 类模板 `genres / shot_templates / style_packs / workflow_packs / action_templates / voice_presets / project_templates`，`workflow_pack_for(stage)` / `action_template(id)` / `list_workflow_bindings()`，模板包 `export_pack / validate_pack / import_pack`，用户包合并到 `<data_dir>/drama/templates/user_pack.json`）与随包数据 `src/local_ai_hub/drama/data/*.json`（已加入 `pyproject.toml` package-data 与 `LocalAIHub.spec` 打包，`collect_submodules("local_ai_hub.drama")`）：**8 个题材预设**（都市逆袭、悬疑推理、古风权谋仙侠、校园青春、末世科幻、情感甜宠、职场、民俗怪谈，各含完整人物/资产/场景/镜头骨架）、**14 个分镜模板**、**8 个风格包**（含 `cinematic-real` 16:9 960×540、`guofeng-ink` 9:16 等）、**19 个白模动作模板**、**6 个工作流模板包**（`qwen-image` 关键帧、`minimax-i2v` 图生视频、`seedvr2-upscale` 超分、`whitebox-previs` 白模、`indextts-voice` 配音、`flux-image` 资产图；内置 `workflow=null` 需导入带真实工作流的模板包）、**10 个音色预设**、**3 个项目模板**。`drama/prompts.py` 新增中文画面语义提示词生成（关键帧、图生视频、负面词、白模预演、TTS 配音行、角色三视图设定稿、资产设定稿、分镜指令）与 `apply_prompt_defaults`（只补全不覆盖；`create_project` 与 `import_project` 自动补齐）。示例：`examples/drama/urban-reversal-quick.project.json`（可直接导入的完整项目包）、`examples/drama/showcase.template-pack.json`（可选模板包）与 `examples/drama/README.md`。
- **AI 漫剧生态入口四端一致**：REST 新增 `lifecycle/api/routes_drama.py`（43 个端点，挂载 `/api/drama/*`；`wiring.py` 映射 `DramaNotFound→404`、`DramaValidationError→400`、`DramaStateError→409`、`DramaError→400`，响应同时含中文 `detail` 与结构化 `error{code,message}`）；CLI 新增 `drama_cli.py`（`local-ai-hub drama [list|templates|create|show|continue|shot|rerun-failed|checklist|export|import|tasks|logs|templates-export|templates-import|capabilities]`，`--json` 全支持，错误退出码 2）；MCP 新增 `lifecycle/services/drama_tools.py`（19 个工具：9 只读 `get_drama_capabilities / list_drama_templates / list_drama_projects / get_drama_project / get_drama_checklist / list_drama_tasks / get_drama_task / export_drama_project / export_drama_template_pack`；10 写且受 `mcp_write_access` 门控 `create_drama_project / import_drama_project / delete_drama_project / continue_drama_project / rerun_failed_drama_shots / run_drama_shot / update_drama_shot / approve_drama_character / import_drama_template_pack / regenerate_drama_prompts`；内置工具共 **66** 个：32 只读 + 34 写）。`container.py` 将 `self.drama = DramaService(self)` 提前到 `ToolRegistry` 之前，轻量测试容器缺 `drama` 或 `paths` 时工具注册自动跳过。
- **桌面「AI 漫剧」页面（第二十个页面）**：新增 `desktop/pages/drama.py`（`DramaPage(container, ctx)`，左栏顶级分组「AI 漫剧」，场记板图标 `film`）——能力徽标与占位预览提示条、项目库卡片（进度/当前阶段/占位/失败/待拍板徽标）、新建（模板/题材/风格/集数）与导入项目、项目概览与「继续制作 / 重跑失败镜头」一键操作、8 阶段进度、剧集→场次→镜头分镜看板（景别/运镜/时长/角色/对白/心声/5 个镜头级阶段徽章、单镜头「重跑本镜头」、超过 40 镜头折叠并可按集切换）、角色与资产面板（待拍板角色「拍板定稿」）、任务与日志、成片清单预览、导出项目与模板包导入/导出；全部服务调用走 `run_task` 后台线程，深色主题沿用现有 `theme.py` 与设计系统。
- **文档**：新增 `docs/DRAMA.md`（使用说明：流水线、桌面/CLI/REST/MCP 入口、模板包、适配器扩展、真实服务接入、创作规范、数据目录）与 `docs/drama-architecture.md`（内部契约）；更新 `docs/MCP.md`（工具数 47→66 及漫剧工具条目）、`docs/DESKTOP.md`、`docs/USER_GUIDE.md`、`README.md`。

### Tests

- 新增 `tests/test_drama_pipeline.py`（15 个用例：占位全流程、幂等回放、失败隔离与 `rerun_failed`、单镜头重跑、文本模型回退、ComfyUI 工作流提供者成功/失败、TTS 与 ffmpeg 合成、离线禁用网络探测等）、`tests/test_drama_templates.py`（26 个用例：模板数量与引用完整性、风格/分镜/项目构建、提示词生成、模板包校验与导入导出、示例包可导入）、`tests/test_drama_api_cli_mcp.py`（13 个用例：REST 全链路与错误映射、CLI 全流程、MCP 读写门控与参数校验）、`tests/test_drama_desktop.py`（11 个离屏用例：项目库/新建/导入、看板、角色拍板、继续制作、失败与重跑、导出/清单、模板包、导航一致性）；`tests/test_desktop.py` 导航断言更新为 9 个分组 / 20 个页面；`tests/test_packaging_spec.py` 修正 datas 解析并校验 `local_ai_hub/drama/data` 随 EXE 打包。全量 pytest **888 passed, 1 skipped**（真机 opt-in）；`ruff check`、`ruff format --check`、`mypy`、`scripts/check_version.py` 通过。
- 版本号升至 0.10.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 三处一致），重建 `dist\LocalAIHub.exe`、刷新桌面快捷方式并 `--smoke-test` 通过。

## [0.9.0] - 2026-12-21

### Added

- **系统体检 / 诊断与修复建议**：新增 `lifecycle/services/diagnostics.py`（`DiagnosticsService(container).run(refresh, quick)`）汇总 8 类检查——硬件与加速器兼容、Python 解释器（≥3.11 / 误把 EXE 当 Python）、Git/ffmpeg/Ollama/ComfyUI 工具链（只读查询，不启停进程）、本地端口占用（ComfyUI 端口 / 8765 / 11434 / 8080 / 8081，不杀进程）、数据目录与磁盘、配置与 SQLite 完整性（`PRAGMA integrity_check`、损坏备份提醒）、最近错误日志（`app.log` / `desktop-crash.log` / `startup-error.txt` / `launcher-error.txt` 尾部）、最近失败部署；每项给出中文摘要与可操作修复建议，单项探测异常隔离不拖垮整体。REST：`GET /api/diagnostics`、`GET /api/diagnostics/summary`；CLI：`local-ai-hub diagnose [--quick] [--json] [--fail-on-warn]`；桌面端新增第十九个页面「**系统体检**」（左栏「系统设置」组，`desktop/pages/diagnostics.py`：总体状态横幅、分组检查卡片、重新体检、复制/导出 JSON 报告、打开日志目录）。全新数据目录缺少 `settings.json` / 数据库时按首次启动自动初始化处理为 `info`，不再误报 `error`。
- **配置与模型登记备份导出 / 安全导入恢复**：新增 `lifecycle/services/backup.py`（`BackupService`、`BackupError`）。导出包 `schema_version=1`、`kind="local-ai-hub-backup"`，含 settings（默认脱敏：密钥类键置 `***`、路径类键只留文件名，`--raw` 才保留原值）、模型登记记录与技能状态快照；`validate_bundle` 校验根结构 / 版本 / settings 段与值（复用 SettingsService 校验规则）/ 记录结构 / 大小上限（5 MB、5000 条）；`import_bundle(dry_run=...)` 写入前自动快照到 `<data_dir>/backups/<时间戳>/`，settings 按段合并且脱敏占位值不覆盖现有真实密钥，模型登记按 `uid` upsert 不删除既有记录、陈旧 `running` 状态自动降级，非法/损坏备份整体拒绝且不改动任何现有数据；原子写（tmp + replace）。REST：`GET /api/backup/export?redact=&download=`、`POST /api/backup/validate`、`POST /api/backup/import?dry_run=`（非法 → HTTP 400 + 中文 detail）、`GET /api/backup/info`；CLI：`local-ai-hub backup [export|validate|import] [--output] [--input] [--raw] [--dry-run] [--json]`；「系统体检」页内置备份导出、预览导入与恢复卡片。`lifecycle/api/__init__.py` 的 `LIFECYCLE_ROUTERS` 扩至 11 个路由模块。
- **自定义 OpenAI 兼容模型服务端点管理（生态扩展）**：新增 `lifecycle/services/endpoints.py`（`EndpointService`）持久化 `<data_dir>/endpoints.json`（原子写、损坏文件先备份 `endpoints.json.corrupt-<时间>` 再回退空表、`RLock`、字段校验与稳定 id）；支持 `protocol` `openai` / `ollama`、默认模型与自定义请求头；**安全门控**：默认只允许回环/局域网/私网地址，公网主机必须显式 `allow_remote=True`，读/列表/导出/MCP 返回只给 `api_key_set` 与后 4 位提示，错误与探测结果永不回显明文密钥；健康检测 `probe()` 探测 `GET {base_url}/models`（不重复拼 `/v1`、失败尝试 `/v1/models` 一次、解析 OpenAI `data[].id` 与 Ollama `models[].name`、超时/HTTP 错误转中文可读原因、结果持久化 `last_probe`）；预设 `export_preset` / `validate_preset` / `import_preset(mode=merge|replace, dry_run)`（merge 缺密钥保留现有密钥、导入前自动备份）。REST 9 条：`GET/POST /api/endpoints`、`GET/PUT/DELETE /api/endpoints/{id}`、`POST /api/endpoints/{id}/probe`、`POST /api/endpoints/{id}/enabled`、`GET /api/endpoints/preset/export`、`POST /api/endpoints/preset/validate`、`POST /api/endpoints/preset/import`；CLI：`local-ai-hub endpoints [list|add|update|remove|enable|disable|probe|export|import]`（`ecosystem_cli.py` 注册进主解析器，`--json` 全支持）；MCP 新增 6 个工具（只读 `list_model_endpoints`、`probe_model_endpoint`；写且受 `mcp_write_access` 门控 `add_model_endpoint`、`remove_model_endpoint`、`set_model_endpoint_enabled`、`import_model_endpoint_preset`；内置工具共 **47** 个：23 只读 + 20 写）；桌面「设置」页新增「外部模型服务（OpenAI 兼容端点）」卡片（列表、添加、探测、启停、删除、预设导出/导入）。
- **兼容性收尾（桌面 UI 与引导 / 部署提示）**：`settings_service` 新增 `runtime.python_exe`（空 = 自动探测；strip、允许中文与空格、上限 1024），解析优先级兼容顶层 `python_exe` 与 `runtime.python_exe`；`SettingsService.update()` 检测到解释器变化后自动清理 `envpython` 候选缓存与 `config` 系统 Python 缓存；`config.clear_python_discovery_cache()`、`config.configured_python_exe()` 新增；`deploy/adapters/comfyui.py` 端口被占用顺延到空闲端口后，原子写回 `settings.json` 的 `workbench.comfyui_port`（`persist_workbench_comfyui_port`）实现跨重启持久化。新增纯逻辑模块 `compat_notes.py`（`summarize_compatibility` / `restricted_python_notes`，覆盖 CPU-only、NVIDIA 驱动不可用、AMD/Intel、无管理员权限、中文/空格路径、Python 缺失/版本过低、受限 Python 模型汇总）；桌面「模式与开关」新增「运行时与硬件兼容」卡片（当前解释器、候选列表、自动探测/手动/浏览、中文提示与保存），「总览」新增兼容徽标与 `why` 说明，「环境引导」欢迎/体检/检测视图复用同一套结论；`OnboardingService.detect()/report()` 附带 additive 字段 `compatibility`（既有契约不变）。
- **单实例、滚动日志与启动可观测性**：新增 `instance.py`（跨平台 OS 级文件锁 `SingleInstanceLock` / `acquire_single_instance`，锁文件 `<data_dir>/local_ai_hub.instance.lock` + 旁车 `instance.json`；进程退出/崩溃由 OS 自动释放，陈旧锁不阻塞；IO 故障降级放行；`--smoke-test` / `--version` / `--mcp-stdio` / `--skill-search-run` / 不同 `--data-dir` / `--no-single-instance` 不加锁，第二实例记日志并友好提示后返回 0）；新增 `observability.py`（`setup_file_logging` 幂等挂载 `RotatingFileHandler`：`<data_dir>/logs/app.log`，2 MiB × 3 备份、UTF-8、复用 `LOG_FORMAT` + 敏感 query/裸 `key=value` 凭据打码；`startup_banner` / `log_startup` 启动横幅记录版本/平台/是否冻结/数据目录/脱敏参数；`tail_log_file` / `collect_log_tails` 安全尾部读取；`detach_file_logging` 清理；失败返回 `None` 不打断启动）。`desktop_app.py` 与 `lifecycle/cli.py` 接入文件日志与启动横幅，崩溃钩子保留原 `desktop-crash.log` / `startup-error.txt` / 弹窗链路并追加滚动日志；Web CLI 新增 `--log-level`、`--no-file-log`（或 `LAH_NO_FILE_LOG=1`）。
- **新增文档**：`docs/compatibility.md`、`docs/diagnostics-and-backup.md`、`docs/endpoints.md`、`docs/reliability.md`。

### Tests

- 新增测试：`tests/lifecycle/test_compat_runtime.py`（21）、`tests/test_compat_desktop.py`（4）、`tests/lifecycle/test_diagnostics.py`（6）、`tests/lifecycle/test_backup.py`（7）、`tests/test_diagnostics_api.py`（7）、`tests/test_diagnostics_desktop.py`（6）、`tests/test_cli_diagnostics.py`（9）、`tests/lifecycle/test_endpoints.py`（11）、`tests/lifecycle/test_endpoint_tools.py`（5）、`tests/test_endpoints_api.py`（3）、`tests/test_endpoints_cli.py`（5）、`tests/test_endpoints_desktop.py`（3）、`tests/test_instance.py`（9）、`tests/test_observability.py`（11）、`tests/test_desktop_startup.py`（6）。`tests/test_desktop.py` 导航断言更新为 19 个页面（系统设置组加入「系统体检」）。全量 pytest **823 passed, 1 skipped**；`ruff check src tests`、`mypy`、`scripts/check_version.py` 通过。
- 版本号升至 0.9.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 三处一致），重建 `dist\LocalAIHub.exe`、更新桌面快捷方式并 `--smoke-test` 通过。

## [0.8.0] - 2026-12-20

### Added

- **外部（上游）MCP 服务器接入：把 Blender 等外部应用的工具接到智能管家、MCP 客户端与 CLI**：新增 `lifecycle/services/external_mcp.py`（仅标准库实现 `ExternalMcpService`），支持三种传输——**Streamable HTTP**（POST JSON-RPC，解析 `Mcp-Session-Id` / `MCP-Protocol-Version` 头、`notifications/initialized` 的 202 应答、SSE 格式回复体与分页 `tools/list`）、**旧版 HTTP+SSE**（`GET` event-stream + `endpoint` 事件 + `POST /messages`，原始 socket 读取，可随时关闭）、**stdio**（子进程 JSON-RPC）；`transport` 可选 `http` / `sse` / `stdio` / `auto`，`auto` 依次尝试 HTTP 桥地址及其 `url` / `/mcp` 变体，再回退 stdio。自动发现本机预设 **blender-mcp**（`<工具目录>\mcp\blender-mcp` 或环境变量 `LAH_BLENDER_MCP_DIR`：HTTP 桥 `http://127.0.0.1:8765/mcp` 优先，回退 `python -m blender_mcp` 并带 `BLENDER_HOST` / `BLENDER_PORT=9876`），并探测 8765 / 9876 端口是否在监听（`ports()`）。外部工具以 `ext__<服务器>__<工具>` 的限定名暴露给 `ToolRegistry`、MCP 服务端与智能管家（每台服务器可单独启用 / 停用、可按工具屏蔽），调用属性与参数 JSON 校验失败均给出可读原因。新增 7 个内置管理工具（内置工具总数 30 → **37**：21 只读 + 16 写）：只读 `list_external_mcp_servers`、`probe_external_mcp_server`；写（受 `mcp_write_access` 门控）`discover_external_mcp_servers`、`add_external_mcp_server`、`remove_external_mcp_server`、`set_external_mcp_enabled`、`call_external_mcp_tool`。外部工具在执行层一律按写操作对待，未开启 `mcp_write_access` 时返回明确拒绝原因。完整链路「本地文本模型 → 智能管家 → blender-mcp → Blender」已在本机真机验证（探测 12 个工具，`ext__blender__get_scene_info` 返回真实场景）。
- **外部 MCP 的 REST API、桌面页与 CLI**：新增 `lifecycle/api/routes_external_mcp.py`（`GET /api/external-mcp`、`/status`、`/ports`、`/tools`；`POST /discover`、`/servers`、`/servers/{id}/probe`、`/servers/{id}/enabled`、`/servers/{id}/blocked`、`/call`；`DELETE /servers/{id}`）`lifecycle/api/__init__.py` 的 `ALL_ROUTERS` 现共 9 个路由模块。桌面端新增第十八个页面「**外部工具**」（左栏「智能管控」组，`desktop/pages/external_mcp.py`）：服务器计数徽章、8765 / 9876 端口实时状态、本机预设候选一键「登记并探测」、手动登记表单（pill 切 `http/sse/stdio/auto`）、服务器卡片（探测 / 停用启用 / 移除，逐工具「填入测试」与「屏蔽 / 放行」）与测试调用区（参数 JSON 校验 + 输出面板）。CLI 新增 `local-ai-hub external-mcp [list|discover|ports|probe|tools|add|remove|enable|disable|block|call]`（`--server --tool --arguments --id --name --transport --url --command --arg --env --cwd --tools --no-probe --json`）。智能管家系统提示词新增外部工具说明与「外部应用操作属写操作，调用 `ext__blender__*` 前先探测」规则。
- **环境引导 REST API（`/api/onboarding/*`，16 个端点）**：新增 `lifecycle/api/routes_onboarding.py`——`GET state / status / summary / guide / report / routes / plan / deployments`，`POST start / step / route / choice / skip / complete / reset / deploy`；`plan` 支持 `route_id` 与 `refresh`，业务错误统一返回 HTTP 400 及中文 `detail`。桌面端、MCP 与 REST 三条入口共用同一 `OnboardingService` 状态文件。
- **环境引导路线纳入 Blender 与 blender-mcp 组件**：`onboarding_guide.json` 新增 `tool` 品类（「工具软件（Blender 等）」），`drama` 与 `custom` 路线末尾各加入两项可选组件 `blender`（检测 `<工具目录>\Blender\blender.exe` 与 PATH 中的 `blender`）与 `blender_mcp`（检测 `<工具目录>\mcp\blender-mcp` / `LAH_BLENDER_MCP_DIR`，开启网络探测时附带「HTTP 桥 127.0.0.1:8765 监听中 / Blender addon 9876 监听中」提示）。`OnboardingService` 支持 `tool_id` 组件：路线覆盖度、组件挑选计划（本机就绪时给出「复用本机 · <工具名>」选项，未安装时给出手动安装提示与说明，选择「跳过」会如实标注）与部署提交均正确处理工具组件；工具组件为可选项，不改变各路线的必选组件总数，也不参与部署任务提交。桌面组件卡片新增 `tool` 品类标签与色调。
- **扫描目录与品类口径统一（单一事实来源）**：新增 `model_dir_catalog.py`，集中维护 ComfyUI 子目录表（主目录 `checkpoints / diffusion_models / unet`，配套组件 `loras / vae / text_encoders / clip / clip_vision / controlnet / embeddings / style_models / model_patches / audio_encoders`，超分 `upscale_models / frame_interpolation`）、自动发现布局、品类关键词、`classify_path` / `classify_name` / `classify_comfy_folder` / `normalize_category` 与共享统计 `build_category_stats` / `asset_stats`。核心 `scanner.py`、`service.py` 与生命周期 `lifecycle/services/discovery.py` 全部改为从该模块派生并保留全部历史公开名（`COMFY_SUBDIRS`、`COMPONENT_DIRS`、`WEIGHT_EXT`、`AUTO_MODEL_SUBDIRS`、`classify_path`、`_folder_category`、`AUX_COMFY_SUBFOLDERS`、`DEFAULT_MODEL_ROOTS`、`classify_name`、`find_comfyui_roots`）；`default_model_roots` 不再硬编码作者机器盘符。两边扫描结果新增附加字段 `asset_stats`（`total` 与分品类计数），`by_category` 一律由同一函数重算，`service._inventory_from_scan` 不再信任缓存中的旧分类统计。同一合成文件树实测两边 `total = 16`、`by_category` 完全一致（`text 2 / image 3 / video 2 / audio 2 / upscale 2 / 3d 1 / component 4`）。

### Fixed

- **环境引导路线推荐不再被已装工具带偏**：路线覆盖度新增 `model_ready / model_total / model_percent`（只统计模型类组件），「空机器推荐 `text-coding`」与「按本机资产选最匹配路线」改为基于模型类覆盖度判定；仅装了 Blender 等工具但没有任何模型的机器不再被推荐为 `drama`。
- **部署引擎收尾竞态的确定性修复**：阶段间收到取消请求时把即将开始的阶段标记为 `cancelled`（此前会停留在 `pending`）；终态日志（部署成功 / 部署失败）改为先写日志再写入终态；结束前先从活动任务表移除任务，避免「看到终态后再取消」竞态。修复 `tests/lifecycle/test_deploy_engine.py` 中两个既有偶发抖动用例（`test_cancel_running_deployment`、`test_successful_deployment_registers_model_and_writes_logs`），并按 uid 取记录消除 `list_models()` 顺序依赖。

### Tests

- 新增 `tests/lifecycle/test_external_mcp.py`（14 个用例 + 1 个需 `LAH_TEST_REAL_BLENDER_MCP=1` 的真机用例：假 HTTP/SSE/stdio MCP 服务器、`auto` 回退、发现预设、管理工具、下游 MCP 暴露与只读拦截、智能管家调用链路、REST 与 CLI）、`tests/test_external_mcp_desktop.py`（2 个用例：登记 → 探测 → 填入测试 → 调用 → 非法 JSON → 屏蔽 / 放行 → 移除；本机候选登记）、`tests/test_scan_unification.py`（8 个用例：两套目录表一致、同一文件树两边 total 与分品类一致、默认根一致、旧字段向后兼容、品类归一化）、`tests/lifecycle/test_onboarding_api.py`（3 个用例覆盖 `/api/onboarding/*` 全部 16 个端点与错误路径）；`tests/lifecycle/test_onboarding.py` 增至 22 个用例（路线与计划包含 Blender / blender-mcp 组件、缺失时回退手动提示、仅装工具的空机器仍推荐 `text-coding`）；`tests/test_desktop.py` 导航断言更新为 18 个页面（含「外部工具」）。全量测试 512 passed, 1 skipped（真机 opt-in）；ruff `check src tests` 与 mypy 干净。
- 版本号升至 0.8.0（`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 三处一致，`scripts/check_version.py` 校验通过），桌面 EXE 与快捷方式同步更新。

## [0.7.0] - 2026-12-20

### Added

- **首次启动「环境引导」向导（Onboarding）**：新增 `lifecycle/services/onboarding.py`（`OnboardingService`）与知识库 `lifecycle/data/onboarding_guide.json`（14 类资产角色的关键词表 + 中文用途说明、工具说明、5 条路线 `drama` AI 漫剧创作全套 / `text-coding` 文本与编程 / `media` 多媒体 / `light` 轻量入门 / `custom` 自定义）。向导共 6 步：硬件体检 → 本机检测（旧模型、LoRA/VAE/编码器等配套组件、工具链，并逐项解释「是干什么用的」）→ 选择路线（按本机覆盖度自动推荐）→ 挑选组件（本机已有的优先复用，缺的从目录推荐可一键部署的模型）→ 安装部署（提交 7 阶段后台任务并对冲突/异常逐项汇报）→ 完成接入（直达工作台 / 编程接入 / MCP / 模型库）。状态保存在 `<lifecycle 数据目录>/onboarding.json`，可随时从左侧「环境引导」恢复；全新数据目录首启自动进入（环境变量 `LAH_SKIP_ONBOARDING=1` 可跳过）。
- **桌面「环境引导」页**：新增 `desktop/pages/onboarding.py`（6 步视图 + 顶部步骤条 + 上一步/跳过/主按钮 + 设备部署轮询），并在 `main_window.py` 接入导航与首启自动进入。
- **深度扫描增强**：`discovery.py` 现在逐文件扫描 ComfyUI 的 LoRA / VAE / text_encoders / clip / clip_vision / controlnet / embeddings / style_models / model_patches（归类 `component` 配套组件）以及 upscale_models / frame_interpolation（归类 `upscale` 超分），支持 `.gguf` 权重；用 `name + path` 匹配用途，避免 `mmproj-*.gguf` 之类附属文件被误判为主模型。本机实测可发现约 40 项 / 165 GB 本地资产且无「待归类」条目。
- **模型用途说明进入常规页面**：新增共享函数 `describe_asset()`，模型库卡片展示「用途 · 角色：说明（何时使用）」；第三方扫描接入（discovered）的模型标注「由外部工具加载与管理，本平台只读登记」，不再显示点了也没用的「启动」按钮。
- **MCP 暴露环境引导（4 个新工具，共 30 个：19 只读 + 11 写）**：`get_onboarding_state`、`get_environment_report`、`list_onboarding_routes`、`deploy_onboarding_route`（写操作，受 `mcp_write_access` 门控）。
- **CLI 新增 `onboard` 子命令**：`local-ai-hub onboard [report|routes|plan|deploy|state|reset] [--route ROUTE] [--refresh] [--json]`，可在终端查看硬件 / 工具链 / 模型用途报告、可选路线、组件计划并部署缺失组件。
- **审计报告**：新增 `docs/local-assets-audit.md`（本机约 199.9 GB 模型权重的分类清单、作用说明与扫描漏收 / 重复副本清单）与 `docs/polish-audit.md`（P0/P1/P2 打磨点及证据行号）。

### Fixed

- **本地 GGUF 文本模型（llama-server）在应用内可用**：工作台对话、智能管家与 MCP `chat_with_model` 不再只认 Ollama——`llamacpp` / `llama.cpp` / `lmstudio` 等带 `endpoint` 的 OpenAI 兼容运行时改走 `POST {endpoint}/v1/chat/completions`（请求体 `messages / temperature / max_tokens`，解析 `choices[0].message.content` 与 `usage`），Ollama 分支保持不变；纯 GGUF 权重文件的提示文案补充 llama-server / LM Studio 路径。
- **本机扫描登记运行中的 llama-server**：`discovery.scan()` 新增 `_scan_llamacpp()`，探测 `coding_tools.server_url`（默认 `http://127.0.0.1:8081`）的 `/v1/models`，把在线模型登记为 `runtime="llamacpp"`、`endpoint`、`port`、`runtime_model`，状态 `running`，可直接在工作台对话或被编程工具接入。
- **编程接入协议修正**：Codex 的 provider 配置由 `wire_api = "responses"` 改为 `wire_api = "chat"`（llama.cpp 不实现 Responses API）；工具清单新增 `protocol` 与 `needs_proxy` 字段，Claude Code 明确标注「Anthropic Messages 协议，需搭配 Anthropic→OpenAI 翻译代理」，不再把它与 OpenAI 兼容链路混为一谈。
- **自定义扫描根包含整个 ComfyUI 目录时**，不再把 `models/diffusion_models` 等子目录误当成一条名为 `diffusion_models` 的模型记录；同时清理了 HuggingFace 缓存分支里重复的 `os.scandir` 死代码，并把 `list_catalog_models` 工具说明中的目录数量改为从目录实时计算（不再写死 47/35/12）。

### Tests

- 新增 `tests/lifecycle/test_onboarding.py`（17 个用例：向导数据一致性、状态持久化与生命周期、路线切换清理、检测注解、深度扫描、路线推荐、本地优先与目录回退计划、部署冲突/异常、MCP 工具暴露）、`tests/test_onboarding_desktop.py`（3 个离屏用例：6 步走查、跳过引导、首启自动进入与完成后回到总览）、`tests/test_cli_onboard.py`（2 个用例）；`test_workbench.py` / `test_mcp_assistant.py` / `test_discovery.py` / `test_coding_tools.py` 补充 OpenAI 兼容对话、llama-server 发现、Codex `wire_api=chat`、Claude `needs_proxy` 用例。全量测试 479 passed。
- 版本号升至 0.7.0，桌面 EXE 与快捷方式同步更新。

## [0.4.9] - 2026-12-19

### Fixed

- 修复退出时偶发 PyInstaller 单文件弹窗「Failed to remove temporary directory: `..._MEI...`」：技能搜索在冻结版中不再通过 `sys.executable` 二次启动 `LocalAIHub.exe --skill-search-run`（短生命周期子进程会额外解包一份 `_MEI` 目录，退出清理时其中的 `_psutil_windows.pyd` 若正被杀毒/索引短暂占用就会触发清理失败弹窗），改为在当前进程内用 `runpy` 执行内置搜索脚本，并保留超时保护与参数白名单校验。
- 版本号升至 0.4.9，桌面 EXE 与快捷方式同步更新。

## [0.4.8] - 2026-12-19

### Added

- 国内外 AI 社区实地调研并落地应用：模型目录扩至 **47 个模型**（官方 35 + 社区无审查 12；文本 32 / 图像 6 / 视频 5 / 3D 4），新增 Qwen3.5 2B 与 Qwen3.5 0.8B 超轻量档；`research_sources` 增至 29 条。
- 为全部 35 个官方模型补充 **73 条已校验的国内社区直达链接**（魔搭 ModelScope / AtomGit HF 镜像 / OpenCSG，字段 `community_links`）；模型广场支持按「魔搭」「AtomGit」「OpenCSG」等社区名搜索。
- 新增 `community_platforms` 社区资料目录（11 个入口：Hugging Face、GitHub、魔搭、魔乐社区、AtomGit、国家超算互联网 AI 社区、OpenCSG、OpenI、OpenBMB、模力方舟 MoArk、HF-Mirror），记录定位、优势、注意事项、选型建议与已校验精选链接；模型广场新增「社区资源」弹窗，模型详情新增「社区与镜像 · 国内直达」卡片。
- 部署设置新增 Hugging Face 下载源切换（官方 `huggingface.co` ↔ 国内镜像 `hf-mirror.com`，配置项 `deploy.hf_endpoint`）；ComfyUI 文件下载与 Python 运行时 `snapshot_download` 均支持主源失败后自动回退备用源，Ollama 模型继续走 Ollama 拉取。
- MCP `list_catalog_models`、`/api/catalog/models` 与推荐计划输出同步暴露 `community_links` / `community_platforms`；版本号升至 0.4.8，桌面 EXE 与快捷方式同步更新。

## [0.4.7] - 2026-12-19

### Added

- 四档位模式补齐一键部署：总览页每个档位卡片新增「一键部署」按钮；档位方案页新增「一键部署本档」批量按钮，并为可部署目录内的首选模型在卡片上新增「一键部署」按钮。
- `MainWindow.confirm_deploy_tier()` 汇总当前档位所有可部署首选模型，确认后一次性创建部署任务并跳转部署中心；本机专属或不在部署目录的品类自动跳过，已部署模型提示跳过避免覆盖。
- 版本号升至 0.4.7，桌面 EXE 与快捷方式同步更新。

## [0.4.6] - 2026-12-19

### Changed

- 桌面端移除各档位模式的「风险」展示：总览四档位卡片不再显示「风险 低/中/高」徽标，档位方案页顶部不再显示 `RISK` 字样，并移除「风险提示」卡片（磁盘预算与规划依据保留）。
- 版本号升至 0.4.6，桌面 EXE 与快捷方式同步更新。

## [0.4.5] - 2026-12-19

### Added

- 桌面「总览」页显存 / 内存仪表改为准实时刷新：新增轻量采样 `sample_live_metrics()`（单次 `nvidia-smi --query-gpu=index,name,memory.total,memory.free,memory.used,utilization.gpu,temperature.gpu` CSV 查询 + 系统内存读取），`HubService.live_hardware()` 以约 1 秒缓存提供实时空闲显存、显存占用率、空闲内存与 CPU 占用，并把结果回写到 45 秒全量硬件快照而不触发档位重算。
- `DashboardPage` 在页面可见时每 2 秒后台轮询并原地更新「显存」「内存」环形仪表，仪表下方显示「实时监测 · HH:MM:SS 更新」；离开页面自动停止轮询，后台任务带令牌防过期回调。进入页面和点击「刷新」会立即拉取一次最新遥测。
- 模型广场进入页面 / 手动刷新时强制重探一次生命周期硬件快照，适配评级中的显存与内存压力不再等 5 秒 TTL。

### Changed

- `HubService.dashboard(refresh=True)` 会把 `refresh` 透传给 `hardware()`，手动刷新立即绕过 45 秒硬件缓存重新探测；`dashboard()` 无参调用保持兼容。
- 版本号升至 0.4.5，README / USER_GUIDE / DESKTOP / ARCHITECTURE 文档与桌面 EXE 同步更新。

## [0.4.4] - 2026-12-19

### Added

- Lifecycle model catalog refreshed against December 2026 community benchmarks (Apidog, Locul, InsiderLLM, Pinggy, PromptQuorum, TechieHub, TechVerdict, WebCraft) and Ollama tag pages: catalog grows from 31 to 45 deployable models (official 33 + community 12; text 30, image 6, video 5, 3D 4).
- Eight 2026 community-pick official text models added via Ollama: Qwen3.5 9B, Qwen3.5 4B, Gemma 4 12B, Gemma 4 E4B, gpt-oss 20B, Qwen3.8 27B, Qwen3.6 35B-A3B, Qwen4 35B-A3B. Six refreshed community uncensored models added: Qwen3.5 9B / 4B abliterated, Gemma 4 E4B / 12B abliterated, Qwen3.8 27B abliterated, Qwen3.6 35B-A3B abliterated.
- Each community pick carries `community_pick: true` and a `community_note` explaining the benchmark evidence; catalog top level adds `research_checked_at`, `selection_summary`, and `research_sources`.
- Desktop「模型广场」adds a「只看社区口碑精选」filter, a research summary banner, and a「社区口碑 · 2026-12 调研」card in model details. MCP `list_catalog_models` and `/api/catalog/models` expose `community_pick`, `community_note`, `selection_summary`, `research_checked_at`, and `research_sources`.

### Changed

- Default recommendation order now matches community consensus by VRAM tier: 8GB VRAM + 16GB RAM → Qwen3.5 9B (alternatives: Gemma 4 E4B, Qwen3.5 4B, Qwen3 8B); 12GB → Gemma 4 12B; 16GB → gpt-oss 20B; 24GB → Qwen3.6 35B-A3B; 32GB+ → Qwen4 35B-A3B. Legacy Qwen3 8B copy is kept as a stable alternative instead of claiming the 8GB default.
- Catalog counts, MCP tool description, tests, README and docs updated (45 models / official 33 / community 12 / text 30). Version bumped to 0.4.4 and desktop EXE rebuilt.

## [0.4.3] - 2026-12-19

### Added

- Lifecycle model catalog (`src/local_ai_hub/lifecycle/data/model_catalog.json`) now distinguishes `source_type: official` vs `community` (with `uncensored: true`) and includes six community abliterated text models pulled through Ollama: Qwen3 4B / 8B / 14B, DeepSeek-R1 7B / 14B, and Qwen4 35B-A3B UD-IQ3_S.
- `ModelCatalog.models(source_type=...)`, `ModelCatalog.stats()["by_source"]`, `AppContainer.catalog_payload(source_type=...)`, `GET /api/catalog/models?source_type=`, and the MCP `list_catalog_models` tool all support filtering official vs community models.
- Desktop「模型广场」adds a 模型来源 filter (全部来源 / 官方模型 / 社区无审查), shows source badges and risk notices on model cards, model details, and the one-click deployment confirmation dialog.
- Default recommendation plans prefer official models as primary picks; community uncensored models remain selectable in the catalog and act as fallback primaries only when no official model fits.

### Changed

- Model catalog count rises from 25 to 31 (text 10 → 16); MCP/docs/tests updated accordingly. Version bumped to 0.4.3 and desktop EXE rebuilt.

## [0.3.7] - 2026-12-18

### Fixed

- Scan roots are classified by directory shape through `classify_root()` (`ollama`, `comfyui`, `generic`). A ComfyUI-shaped root now runs the generic walker as a fallback over all non-ComfyUI top-level directories, so an incidental `checkpoints/`, `diffusion_models/` or `unet/` child no longer hides unrelated models (such as `Qwen3.5-9B`) in the same root. Ollama roots also run the generic fallback while excluding `manifests/` and `blobs/`.
- `~` paths in `LAH_MODEL_ROOTS`, `local_overrides.json` (`model_roots` / `comfyui_dir`) and `COMFYUI_MODELS_DIR` are expanded with `expanduser()` before scanning; explicit roots keep or upgrade their semantic `ollama` / `comfyui` origin during deduplication.
- Ollama manifests that share one weight blob are no longer collapsed to a single tag: all tags produce items and dedupe keys Ollama entries by manifest-relative path, so every installed tag can match `local_match` (for example `qwen3.5:4b` and `qwen3.5:9b` both resolve).
- Export redaction uses a token-classifying path scanner instead of chained regexes: CJK prose containing slashes (`轻松 / 中等 / 吃力 / 榨干`, `图像/视频/3D`) is preserved verbatim, CJK-adjacent drive paths, comma/space/parenthesis paths and URLs/ratios are still handled, and user-home roots (`C:\Users\<name>`, `/Users/<name>`, `/home/<name>`) redact to `<用户目录>` so the Windows username no longer leaks through `model_disk_root` or diagnostic notes.
- Catalog regexes (`RELEASE_RE`, `WORKFLOW_ID_RE`, remote deploy field validators and hostname labels) anchor with `\Z`, rejecting trailing newlines. Remote `deploy.llama_cpp.args` now validates against an explicit whitelist (bounded integer flags, enum flags, loopback-only `--host`, `--port` 1–65535, string-list shape) while local catalogs remain permissive.
- `validate_supabase_url()` validates explicit ports: malformed values and trailing colons are rejected, remote hosts accept only the default HTTPS port 443 (or none), and localhost hosts accept any valid port; the hostname regex also rejects trailing newlines.

### Changed

- Documentation synchronized for 0.3.7 (README, ARCHITECTURE, DEVELOPMENT, USAGE, SUPABASE, SECURITY, FEEDBACK); no catalog data changes (catalog remains v11).

## [0.3.6] - 2026-12-18

### Fixed

- Remote `deploy.comfyui.note` is constrained to a single line without control characters (max 160 chars) when `trusted_sources=True`; `launch_for_model()` collapses all note text with `" ".join(str(note).split())` before embedding it in `#` comments, and remote `deploy.ollama.pull` is validated with `fullmatch` on the raw unstripped value. This closes a newline command-injection path through catalog notes.
- Ollama scanning is dispatched by directory shape (`manifests/` + `blobs/`) rather than `origin == "ollama"`. Explicit `model_roots` / `LAH_MODEL_ROOTS` entries pointing at an Ollama store are no longer swallowed by default-root deduplication, and dedupe preserves the semantic `ollama`/`comfyui` origin.
- Corrupt `scan_cache.json` is atomically renamed to `scan_cache.json.corrupt` and left empty instead of triggering a synchronous rebuild during `HubService.__init__`; only `auto_scan=True` starts the asynchronous rebuild, so `serve --no-scan` keeps startup non-blocking.
- Export redaction now normalizes slashes before matching, uses ASCII path boundaries (paths directly after CJK prose like `位于D:/...` are redacted), handles unquoted paths containing commas, spaces and ASCII parentheses, and strips known prefixes surrounded directly by CJK text without breaking URLs or ratios.
- Disk capacity probe failures are no longer treated as 0 GB: `hardware_metrics()` reports `disk_known`; `evaluate_model()`, requirement diagnostics and `planning_basis()` skip disk capacity restrictions when capacity is unknown (`disk_budget` also exposes `disk_known`), so uninstalled models are not falsely rejected as `insufficient`.
- `empty_note()` only suggests switching to a higher tier when that category actually has models tagged for a higher tier.
- Tier summary totals now use `local_size_gb` for installed primaries and apply `DISK_MODEL_FACTOR` (1.05) to estimated downloads, matching the planner's disk budget.
- `scripts/publish_catalog.py` rejects records over the client's 2 MB limit and explicitly upserts `enabled: true` so disabled remote rows are re-enabled on publish.
- Frontend startup-scan retry on HTTP 409 is bounded (5 attempts with backoff) instead of retrying forever.
- `ModelView` now declares `deploy`, `local_match`, description/score/threshold fields and typed `fit_by_tier` items in the OpenAPI schema.
- `tiers()` / `tier()` warm the environment probe before computing the cache token and recheck the token under the lock before publishing results, avoiding an extra full tier rebuild on first screen and preventing stale cache backfill.

### Changed

- Documentation synchronized for 0.3.6 (README, ARCHITECTURE, DEVELOPMENT, USAGE, SUPABASE, SECURITY, FEEDBACK); no catalog data changes (catalog remains v11).

## [0.3.5] - 2026-12-18

### Fixed

- Disk budget is now a post-download model (`tiers.py`): `download_size = 0` for installed models and `size * 1.05` for uninstalled ones, `disk_ok = disk_free - download_size >= 8`, and `disk_stream = min(disk_cap, size)` only when `disk_ok`. Installed models no longer degrade as free space shrinks (e.g. Qwen4-35B stays `extreme` at 18 GB free), while uninstalled models that cannot download with 8 GB headroom are rejected as `insufficient` before the `ideal/good/extreme` branches instead of being labeled `good`; disk reasons are reported separately from memory limits.
- Ollama scans now close the loop: `match_catalog()` registers `name` (`model:tag`) and manifest `relative` as virtual candidates (returning the blob path as raw), and the 5 Ollama catalog entries declare `downloadable: true` with `local_match` patterns. Installed Ollama tags skip `ollama pull` and run directly with a hint.
- Non-ASCII API tokens no longer crash protected routes: `create_app` rejects `LAH_API_TOKEN` / `--token` values outside visible ASCII (33–126) with a clear `ValueError`, and header comparison uses UTF-8 byte-level `secrets.compare_digest` so malformed non-ASCII headers return 401 instead of 500.
- Dotted directory names (`Qwen3.5-9B`, `Hunyuan3D-2.1`) are no longer mistaken for files: `{MODEL_DIR}` / `{MODEL_ROOT}` use a weight-extension allowlist plus `is_file()` fallback, fixing paths that do not exist yet.
- Downloaded `.ps1` launch scripts now include a UTF-8 BOM so Windows PowerShell 5.1 does not garble Chinese comments or CJK model paths (`.sh` scripts stay BOM-free).
- Remote catalog trust boundary hardened: remote (`trusted_sources=True`) snapshots validate `deploy.*` command fields against strict templates and allowed placeholders (Ollama pull tags, llama.cpp repo/file/filename/args/exe/script/mmproj, ComfyUI download, Python entry/repo/download); the console shows a remote-source warning and disables script download when a remote catalog is active. `supabase_schema.sql` explicitly revokes table privileges and grants only `SELECT`; client queries add `enabled=eq.true`; `publish_catalog.py` reuses the client `validate_supabase_url()`.
- `NaN`/`Infinity` are rejected in catalog, scan cache, remote cache, and `tiers.json` parsing/validation (`math.isfinite` plus `json.loads(parse_constant=...)`), preventing malformed JSON from causing response-serialization 500s.
- Background auto-scan: `HubService(auto_scan=True)` scans in a background thread without blocking startup (corrupt caches rebuild synchronously), `serve --scan` defaults to on with `--no-scan` to disable, the UI retries silently on 409 conflicts, and `saveRoots` no longer reports a refresh failure as a save failure.
- `{PYTHON}` and the environment panel share `resolve_python_exe()` (`LAH_PYTHON` > `local_overrides.python_exe` > `sys.executable`); a missing configured interpreter is reported as `missing`.

### Changed

- Catalog v11 (2026-12-18): Ollama entries `qwen3.5-4b`, `gemma4-e2b`, `gemma4-e4b`, `qwen3.5-9b`, `gemma4-12b` are `downloadable: true` with `local_match` tags; `is_local_only()` centralizes the downloadable/local-only rule (15 downloadable / 14 local-only remain).
- README tier table now distinguishes reference-machine local-only entries (`*`) and lists downloadable fallbacks for clean machines (RealESRGAN x4plus, TripoSR, faster-whisper, Ollama Qwen/Gemma), and documentation is synchronized for 0.3.5 / catalog v11 (README, ARCHITECTURE, USAGE, DEVELOPMENT, SUPABASE, SECURITY, FEEDBACK, CONTRIBUTING).

## [0.3.4] - 2026-12-18

### Fixed

- Non-UTF-8 `local_overrides.json` / `remote_catalog.json` / `settings.json` no longer crash startup: `UnicodeDecodeError` is caught alongside JSON/OS errors; strict saves still raise `LocalOverridesError` and preserve the original bytes, while remote cache reads log a warning and degrade to no cache.
- Download/launch guidance for uninstalled models: ComfyUI free-text `note` is never used as a destination path; SDXL 1.0 has structured `download` metadata (`sd_xl_base_1.0.safetensors` → `models/checkpoints`) and no longer points at the deleted placeholder `.json`; faster-whisper downloads include `config.json`, `tokenizer.json`, `vocabulary.txt`, and `preprocessor_config.json`; installed HF hub caches (`models--*`) resolve `{MODEL_DIR}` to the real `snapshots/<rev>` directory.
- Scanner keeps child models when a container directory has loose weights: plain directories aggregate only direct files and continue into subdirectories, while HF/diffusers/TTS caches keep whole-tree aggregation; HF cache items record `model_dir` (snapshot path).
- `timed_out` is no longer abused for root-limit truncation: scans expose `truncated_reason` (`deadline` / `root_limit` / `item_limit`), and deadline logging only fires for real timeouts.
- API/documentation drift: unknown tier keeps 404 (ARCHITECTURE corrected); `anon_key` + `clear_anon_key=true` now returns 422 instead of silently clearing; README tier table footnotes the 8GB easy-tier SDXL 5/6 result.
- Catalog v10 (2026-12-18): removed stale `badge: new` from gemma4-e2b/e4b, qwen-image-edit-2511-local and indextts-2.5-local; `_is_new` refuses `badge: new` when a valid release is older than the 6-month cutoff; aligned qwen4-35b-a3b `source_url` with its GGUF repo; rewrote extreme-tier warning as 8GB/16GB reference-machine tuning with both local and download launch parameters; llama.cpp supports explicit `filename` and no longer doubles `.gguf`.
- Frontend cache invalidation: `invalidateAfterCatalogChange()` clears `modelsLoaded`, `fullRecs`, `localLoaded` and stale local data on sync/reset; `scanLocal()` clears `fullRecs`; truncation reason is shown in scan UI.
- Dashboard/API field consistency: `dashboard.local_scan.installed_count` (and roots scan summary) uses `installed_count`; `/api/v1/local-models` keeps the `installed_models` list.
- CLI `--token` help now prefers `LAH_API_TOKEN` because command-line flags appear in process listings.

### Changed

- CI hardening: added per-ref `concurrency` with `cancel-in-progress`, `timeout-minutes: 30` on every job, and macOS smoke now runs on pull requests / `workflow_dispatch` only (hosted macOS runners were queuing past GitHub's 15-minute limit and cancelling push-to-main runs).
- Documentation synchronized for 0.3.4 / catalog v10 (README, ARCHITECTURE, USAGE, DEVELOPMENT, SUPABASE, SECURITY, FEEDBACK, CONTRIBUTING), including TestClient loopback `base_url` guidance.

## [0.3.3] - 2026-12-18

### Added

- IPv6-safe host allowlist middleware (`_HostAllowlistMiddleware`): parses `Host` with `urlsplit`, accepts `[::1]:8765` across Starlette versions (including 0.46), and rejects malformed/missing hosts with 400. Raised the tested FastAPI floor to `>=0.116` and added a CI minimum-dependency job (`fastapi 0.116.0 / starlette 0.46.2 / httpx 0.28.1 / pydantic 2.11.7`).
- Remote catalog rollback entry points: `DELETE /api/v1/catalog/remote`, `local-ai-hub catalog reset [--json]`, and the console「恢复内置目录」button; `sync_status()` now reports `catalog_source` (`builtin` / `remote`) and skips re-reading/validating an unchanged `remote_catalog.json` by mtime/size signature.
- OpenAPI token documentation: with `--token` / `LAH_API_TOKEN`, `/openapi.json` declares `BearerAuth` (`HTTPBearer`) and `ApiKeyHeader` (`X-API-Token`) security schemes and marks every protected `/api/*` operation (`/api/health` excluded), so Swagger/ReDoc Try-it-out and generated SDKs can authenticate.
- Official-index reproducible lock: `uv.lock` now resolves all 38 registry packages from `https://pypi.org/simple` (no third-party mirror binding); `scripts/check_locks.py` verifies official registry + `requirements-dev.lock` parity in CI and Release.

### Changed

- RAM low-memory warning now actually uses the documented 55% watermark (`RAM_LOW_WATERMARK = 0.55`; previously code still used 45% while docs said 55%); VRAM watermark extracted as `VRAM_LOW_WATERMARK`.
- Saving roots while a scan is running now reserves the scan slot before writing `local_overrides.json`: busy requests return HTTP 409 and leave the config untouched (`rescan:false` still saves without scanning).
- Corrupt or non-object `local_overrides.json` is reported via `config_error` on `/api/v1/settings/roots` and refuses writes with 422 instead of silently replacing user `local_match` rules; startup remains non-fatal.
- `ModelCatalog.replace()` always validates with `trusted_sources=True`; Supabase URL validation rejects backslashes, percent escapes, whitespace, invalid labels and leading/trailing/double dots.
- Docs/README/USAGE/SECURITY/FEEDBACK/CONTRIBUTING/DEVELOPMENT synchronized for version 0.3.3, remote catalog reset, IPv6 host parsing and official-index locks.

### Fixed

- IPv6 loopback Host headers no longer fail with 400 on Starlette 0.46 (regression test `test_ipv6_loopback_host_is_accepted` passes on both old and locked dependency versions).
- `PUT /api/v1/settings/roots` no longer returns 500 after persisting config when a scan is already active.
- `sync --status`/dashboard catalog source is explicit and remote snapshots can be rolled back without manually deleting files.
- Swagger UI / OpenAPI now expose authentication schemes when API tokens are enabled.

## [0.3.2] - 2026-12-17

### Added

- Catalog v9: optional `family` metadata on paired local/downloadable entries (`qwen4-35b-a3b`, `faster-whisper-medium`, `realesrgan-x4plus`, `trellis-2`); validation for `family` and 0–10 `quality_score` / `speed_score`; `ModelCatalog.stats()` exposes `families` and search includes `family`.
- Family-aware dedupe: `new_model_recommendations()` no longer recommends a downloadable model when a sibling of the same family is installed; `local_inventory()` dedupes installed entries by family and exposes `installed_families`; `ModelView` exposes `family` / `family_installed`. `_cutoff_month()` now uses a true inclusive 6-month window (Dec 2026 → Jul 2026).
- Cross-platform launch commands: `_launch_context()` injects `platform`; placeholders `{PYTHON}` / `{EXE}` / `{BAT}` replace hardcoded `python`, `llama-server.exe` and `.venv\Scripts\python`; POSIX contexts drop `.exe` and Windows-only PowerShell script hints; commands avoid `&&` (PowerShell 5.1 safe) and quote Python paths containing spaces. Command dialog can download a `.ps1` / `.sh` launch script. ComfyUI entries without installed weights now emit a download/source hint (`deploy.comfyui.download={repo,file,dest}` supported) in addition to the self-supplied workflow note.
- Budget hardening: `vram_cap = max(0, vram - 0.75)` (`VRAM_PLANNING_RESERVE_GB`); RAM reserve floor by OS (Windows 4 GB / macOS 3.5 GB / Linux 3 GB); `summary.disk_budget` sums planned downloads + largest pagefile requirement against target-disk free space and warns when the whole tier does not fit. `ModelFit` exposes `vram_reserved_gb` / `ram_reserved_gb`; `DashboardTierSummary` exposes `disk_budget`.
- API token safety: frontend reads the token only from the URL fragment `#token=` (never `?token=`) and strips it from the address bar; `SensitiveQueryFilter` masks token-like query parameters (`token=***`) on uvicorn access/error logs.
- Concurrency and durability: non-blocking scan/sync operation lock returns HTTP 409 on overlapping requests; `save_scan_cache` logs a warning on write failure; `atomic_write_text` fsyncs the POSIX directory after replace and retries Windows `PermissionError` briefly.
- Accessibility & guidance: dashboard gauges and tier pressure meters expose `role="progressbar"` / `aria-valuenow`; command dialog restores focus to its trigger on close; dashboard explicitly notes Apple Silicon unified-memory GPUs are planned in CPU mode and displays `accelerator.note`.
- CI/testing: `requirements-dev.lock` (exported from `uv.lock`) pins CI/release dependency versions; regression tests for family dedupe, 6-month cutoff, PowerShell 5.1/POSIX launch safety, disk budget, 55% low-memory warnings, 409 concurrency conflicts, log redaction, fsync/replace retry and log warning paths, clean-machine easy coverage, and profile buckets.

### Changed

- Profile labels now use `round(vram)`: `≤6GB 入门级 / 7–9GB 主流级 / 10–13GB 中高端级 / 14–23GB 高端级 / ≥24GB 旗舰级` (e.g. `6GB 入门级`, `8GB 主流级`, `12GB 中高端级`, `16GB 高端级`, `24GB 旗舰级`).
- Low free VRAM/RAM warnings trigger below 55% instead of 45%.
- Docs/README/USAGE/SECURITY/FEEDBACK/CONTRIBUTING synchronized (catalog v9, version 0.3.2, reserve budgets, `#token=`, no `\u300c` escapes, `requirements-dev.lock`); `uv.lock` local package version bumped to 0.3.2.

### Fixed

- Installed local bundles no longer trigger duplicate downloadable「新模型」recommendations for the same model family.
- Generated commands are pasteable in Windows PowerShell 5.1 and usable on macOS/Linux without hardcoded `.exe` / `.venv\Scripts\python`.
- API tokens no longer appear in query strings or access logs in plaintext.
- Whole-tier downloads + pagefile exceeding target disk space now surface a clear warning instead of only per-model checks.
- Hardware profile labels no longer mislabel 6GB cards as「6–8GB」or 12/16/20GB cards as「旗舰级」.
- Documentation drift (escaped `\u300c`/`\u300d`, stale catalog example versions, old profile labels, `pip install` wording) corrected.

## [0.3.1] - 2026-12-17

### Added

- Observability: package logging via `config.configure_logging()` / `LAH_LOG_LEVEL` (default INFO, called by CLI and API factory); startup auto-scan/auto-sync, hardware/environment probe degradation and timings, root updates, partial/full scans and catalog sync results/failures are logged; `sync_status()` / `/api/v1/catalog/status` expose `last_error`.
- Catalog freshness: snapshots older than `CATALOG_STALE_AFTER_DAYS = 180` are flagged (`age_days / stale / stale_after_days` on catalog stats, dashboard, and recommendations); stale catalogs ignore `badge: new` and use the current date for the 6-month `NEW` cutoff. Dashboard and recommendations UI show a stale-catalog notice.
- macOS / Apple Silicon probes: `sysctl machdep.cpu.brand_string` / `hw.model` / `hw.memsize` fallbacks and `system_profiler SPDisplaysDataType -json`; Apple Silicon GPUs are reported with `vendor="apple"`, `unified_memory=true`, `vram_total_gb=null` and a CPU-planning note. Linux DRM sysfs `mem_info_vram_total` now fills VRAM (`memory_source="drm_sysfs"`).
- Vendored asset provenance: Swagger UI 5.17.14 / ReDoc 2.1.5 license files, `static/vendor/VENDORED.md`, `scripts/vendor_manifest.json` and `scripts/check_vendor.py`; CI and Release validate hashes/licenses. Release now installs the built wheel into a fresh venv and verifies packaged data/static/vendor/py.typed files.
- `DashboardTierSummary` response model accurately describes the flat dashboard tier cards; `ModelFit` exposes `tier_size_cap_gb`; tier summaries/cards expose `pressure_label` / `pressure_basis`.
- Regression tests for malformed `settings.json`, spaced/quoted/CJK export redaction, low-memory hard-tier ordering, stale catalogs, macOS/Linux DRM probes, CLI configured-root output, vendor manifest integrity, defensive `ModelCatalog.data` copy, logging and `last_error`.

### Changed

- Tier size caps (`budgets.max_model_size_gb`) are tier-intent guardrails again and are no longer scaled by detected VRAM: easy/balanced stay lightweight on a 24 GB card while hard/extreme accept resident large models; over-cap reasons explicitly say「超出档位定位上限」.
- Candidate ordering outside the `extreme` tier ranks resident (`ideal`/`good`/`tight`) candidates above SSD-streaming `extreme` candidates; the curated `extreme` tier still promotes its streaming bundles. A 6 GB VRAM / 8 GB RAM machine's hard tier no longer picks a streaming-only model over available resident alternatives.
- Pressure percentages are labeled「档位固有压力」(`pressure_basis="tier_budget"`): derived from tier budgets, not a measured device load.
- API token transport is header-only (`Authorization: Bearer` / `X-API-Token`); the legacy `lah_api_token` cookie branch was removed to reduce CSRF surface (console keeps `sessionStorage` + one-time `?token=`).
- Malformed `settings.json` (top-level non-object, unreadable JSON, or non-dict `supabase` node such as `{"supabase": ["oops"]}`) now degrades to defaults with a warning; `raw_config` / `update_config` defensively coerce non-mapping nodes, and startup probes/sync/scan failures are logged instead of crashing.
- Export redaction is hardened with a path-key whitelist plus boundary-aware configured-root prefix replacement and a quote-aware path tokenizer: spaced, quoted and CJK paths no longer leak directory suffixes, while bare drive mounts (`C:\`) are never collected as prefixes and URLs/ratios stay intact.
- Profile label at 6–8 GB VRAM is now「6–8GB 独显级」instead of「8GB 级笔记本」.
- Catalog v8 metadata/changelog update (model entries unchanged); app version 0.3.1 (and `uv.lock` local version).

### Fixed

- `HubService()` no longer raises `AttributeError: 'list' object has no attribute 'get'` when `settings.json` contains `{"supabase": ["oops"]}`; `update_config` rewrites the malformed node as a mapping.
- Default `export` no longer leaks `My Models\qwen` suffixes for spaced paths or quoted launch paths with spaces/CJK.
- CLI `local-ai-hub scan` now lists actual configured roots (including `LAH_MODEL_ROOTS` / overrides) with origin and free space instead of falsely reporting「未配置」, and warns that `--roots` partial results overwrite the full scan cache.
- Dashboard API no longer pads flat tier summaries with empty `TierPlan` defaults (`tier: {}`, `summary: {}`, `categories: []`, `all_local_roster: []`); OpenAPI now references `DashboardTierSummary`.
- Frontend tiers page shows an error state when tier data fails to load; dashboard catalog card and recommendations show stale-catalog warnings.

## [0.3.0] - 2026-12-17

### Added

- Four-tier planner (easy / balanced / hard / extreme), hardware and toolchain probes, read-only local model scanner (ComfyUI, HuggingFace, llama.cpp, Ollama manifests, TTS/ASR/upscale/3D layouts) and matching against a 29-model catalog.
- FastAPI service plus zero-build dark web console (dashboard, tiers, model matrix, local scan, Supabase sync), CLI (`serve / doctor / scan / tiers / models / sync / export`) and self-hosted Swagger UI / ReDoc under `static/vendor/`.
- Supabase catalog sync with streaming 2 MB cap, rollback protection, diff summaries, trusted source-host validation, background auto-sync, `publish_catalog.py` publishing flow, RLS schema and catalog publisher checks.
- `GET/PUT /api/v1/settings/roots` and console form to configure model/tool directories, hot-reload `local_overrides.json`, optionally rescan (`rescan: false` saves only), and show env lock hints.
- Optional API token authentication (`serve --token` / `LAH_API_TOKEN`): all `/api/*` routes except `/api/health` accept `Authorization: Bearer`, `X-API-Token` or `lah_api_token` cookie; console accepts `?token=` once and stores it for the session.
- `export` with default redaction (`--raw` opt-in), redacting hostname, Windows/POSIX/UNC absolute paths and path/list fields (`llama_cpp_dir`, `comfyui_roots`, `tools_root`, `model_roots`, `disk_mount`, `mount`) to basenames without touching URLs.
- Model-page four-tier fit matrix, "copy all tier commands" action, editorial-score labeling, visible platform limitations, first-run root setup guidance, and API token support in the frontend.
- Parallel hardware and tool-version probes; per-request hardware/environment single-flight caches; explicit tier cache key; scan time budget (20 s), root cap (16) and 800-item cap with `timed_out` / `truncated` reporting.
- Strict catalog validation (including optional field types such as `tags`, `description`, `badge`, `requires_pagefile_gb`, `changelog`, `local_match`, `deploy`) plus mutation/fuzz regression tests and full-endpoint smoke coverage.
- Engineering/CI: single dependency source via `pyproject.toml` (`requirements*.txt` use `-e .`), PR version consistency check, branch coverage gate, macOS smoke job, pytest multi-project import mode and docs alignment.
- Catalog versions v2–v7: 29 models, downloadable audio/upscale/3D entries, first-party HTTPS `source_url` values, `downloadable`/`local_only` stats, clean-machine six-category coverage, and honest self-supplied ComfyUI workflow guidance.

### Changed

- Planning uses stable total RAM as baseline (available memory only drives low-memory warnings), caps SSD streaming to space remaining after model files + headroom, uses the model's actual disk, and reflects installed `local_size_gb` in tier planning.
- CUDA tier size caps scale with detected VRAM (`max(max_model_size_gb, vram_total * 0.9)`); reference-machine limits no longer block a 24 GB card from running a resident 12 GB model.
- Requirement thresholds use a 3% GiB/GB tolerance; removed the dead `budgets.ram_gb` field.
- Local-only catalog entries are enabled only when scanning matches them; they never become tier primaries or download counts on clean machines. ComfyUI entries no longer ship empty-node workflow JSON files and clearly state that users must supply their own workflow.
- `--allow-host` is documented as a Host-header guard, not access control; non-loopback binding prints a token warning; cross-site `Sec-Fetch-Site: cross-site` API requests (including expensive GET probes) are rejected with 403.
- Catalog cards evaluate the best fit across all tier tags; `/api/v1/models` exposes `fit_by_tier` once, supports optional `limit/offset`, and `/api/v1/local-models` omits full `items` unless `include_items=true`.
- Frontend: Supabase status refreshes after save; URL state syncs view/tier; inline-JS-free dynamic escaping; dynamic gauge maxima; no hardcoded years.
- Docs, SECURITY and CHANGELOG aligned with actual behavior; tests are fully offline and CI pins Action SHAs with Dependabot updates.

### Fixed

- Accept IPv6 loopback hosts (`http://[::1]:8765`) by adding bracketed IPv6 literals to the Starlette `TrustedHostMiddleware` allowlist.
- Reject malformed remote catalog optional fields (e.g. `tags: [1]`) before replacement instead of letting search endpoints crash with 500; publish script reuses `validate_catalog(..., trusted_sources=True)` so clients cannot reject a snapshot that publishing accepted.
- Redact arbitrary POSIX mount paths (`/ssd2/...`, `/usr/local/...`, custom mounts), UNC shares and engine/disk directory fields in default `export` output while leaving URLs and ratios untouched.
- Validate `scan_cache.json` with `schema_version` and structure checks so corrupt/outdated caches trigger rescan instead of 500s; scan Ollama manifests to blob sizes; include depth-4 directories; tolerate `custom_nodes.iterdir()` errors.
- Enforce Supabase URL allowlist in `resolve_config()` and `SupabaseCatalogClient.__init__` (not only HTTP settings), reject non-base paths/query/fragment, serialize `update_config`, and surface invalid environment config as `config_error`.
- Require existing directories and cap roots in `PUT /settings/roots`; reject empty/nonexistent/non-directory CLI `scan --roots`; validate `models --category`; validate unknown category/runtime/tier consistently as 422.
- Unify uninstalled download/launch target directories (`<MODEL_ROOT>/<model-id>`), inject launch context (`{COMFYUI_DIR}`, `{TOOLS_ROOT}`), fix faster-whisper placeholder, cross-platform ComfyUI launch and Linux `/` mount matching.
- Parse current `nvidia-smi -q` headers with CSV fallback; parse `CUDA UMD Version` and driver-family CUDA fallbacks; report post-sync catalog version; preserve scan cache on partial HTTP scans; write remote cache before mutating memory.
- Mirror ComfyUI workflow wording into launch output and validation cleanup; remove dead `emptyHints`, `reload_catalog`, `reset_paths_cache`, `workbench` field and unused helpers.
- CI/documentation fixes: `--import-mode=importlib`, Windows/macOS smoke, coverage branch gate, version consistency in PR CI, generated example artifact, and all v4–v7 catalog reference updates.

## [0.2.0] - 2026-12-17

### Added

- FastAPI service, dark zero-build web console, CLI, local model scanner and
  four-tier planner, Supabase catalog sync with rollback protection.