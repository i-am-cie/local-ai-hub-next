# 开发指南

## v0.21.0 个性化硬件识别与推荐引擎

- **GPU 资料库**：`src/local_ai_hub/data/gpu_catalog.json` 是纯数据文件（schema_version 1，249 条），由 `scripts/build_gpu_catalog.py` 生成。修改覆盖范围时先改脚本再运行 `python scripts/build_gpu_catalog.py`，避免手改 JSON 与脚本脱节；条目字段包括 `id/vendor/name/aliases/patterns/typical_vram_gb/vram_variants_gb/architecture/backend/type/also_laptop/priority/notes`。实际显存始终以 nvidia-smi / 系统探测为准，`typical_vram_gb` 只用于匹配与说明。
- **匹配器**：`src/local_ai_hub/gpu_catalog.py` 提供 `normalize_gpu_name`、`is_integrated_gpu_name`、`identify_gpu`、`enrich_gpu`、`load_gpu_catalog`、`catalog_stats`、`format_vram`、`vendor_label`。测试或热更新后如需重读目录可调用 `load_gpu_catalog.cache_clear()` / `_compiled_entries.cache_clear()`。未知 NVIDIA 型号按 vendor + 实际显存回退；核显 backend 固定 cpu 且 `typical_vram_gb` 为 None；Apple 为 unified/mps。
- **推荐引擎**：`src/local_ai_hub/personalized.py` 的 `build_personal_recommendation(hardware)` 是纯函数：输入与 `hardware.detect_hardware()` / `lifecycle/core/hardware.py` 的快照同结构 dict（`gpus`、`accelerator`、`memory`、`cpu`、`disks`/`data_disk`、`os`），输出 `tier{id,band,label,legacy_tier,score}`、`primary`、`scenarios[6]`、`limits`、`alternatives`、`detected`、`detected_line`、`headline`、`simple_summary`、`legacy_tier` 等。容量带：4gb/6gb/8gb/12gb/16gb/24gb/32gb/48gb/96gb 及 igpu/cpu；特殊 profile：apple-unified（pool=ram*0.7-1）、amd-rocm、intel-arc、integrated、cpu-only、unknown-gpu。场景状态为 run/degrade/avoid/cpu_fallback，模板新增模型/后端时必须同时评估 9 个容量带与特殊后端分支。
- **安全策略**：空闲显存 <45% 加限制、<35% 把图像/视频/3D 从 run 降为 degrade（8/12/16/24GB 档）；RAM <8GB 降级重任务；可用磁盘 <60GB 关闭 SSD 流式；多 GPU 默认按主卡不合并显存；独显+核显提示核显不参与；未知 GPU 非文本重场景保守降级；低内存/低磁盘/低空闲显存都会写入 `limits`，不要静默吞掉。
- **兼容旧四档**：`LEGACY_TIER` 映射 4/6/igpu/cpu→easy、8/12→balanced、16→hard、24/32/48/96→extreme；`service.tiers()` / `dashboard()` 返回 `personalized` 与 `recommended_tier`，`tiers.json` 四档模板保留给旧入口，UI 明确标注其为 8/16GB 参考机兼容模板。`onboarding_tier_from_advice()` 把个性化结果映射到首启向导的 light/balanced/high/max（无 personalized 时 `OnboardingAdvisor.recommended_tier()` 保留旧 CUDA/VRAM 规则）。
- **接入点**：`hardware.py` / `lifecycle/core/hardware.py` 探测后逐卡 `enrich_gpu()` 并挂载 `gpu_catalog/model_id/model_name/architecture/gpu_type/catalog_backend`；`profile` 增加 `detected_line` 等展示字段（保留旧 `label/summary`）。`service.py` 在 `hardware()` / `live_hardware()` 重算 `personalized` 并同步缺失的 profile/accelerator 展示字段（`_sync_personalized_fields`）。`api.py` 的 `HardwareResponse` / `TiersResponse` / `TierPlan` / `DashboardResponse` 增加 `personalized`（部分含 `recommended_tier`）。UI 共享组件 `desktop/hardware_advice.py::PersonalizedAdviceCard(advice, simple=False, compact=False)`。
- **测试**：`tests/test_gpu_catalog.py`（目录结构/覆盖/识别/回退/核显/未知卡）、`tests/test_personalized.py`（9 个容量带差异、安全护栏、AMD/Intel/Apple/核显/CPU/未知/多卡）、`tests/test_v0210_personalized_integration.py`（service/API/onboarding 映射/UI 卡片渲染）。旧 `test_v0140_dual_mode_ui.py` 的 APP_VERSION 断言随版本更新为 0.21.0。

## v0.20.2 单实例误唤醒豆包修复（`instance.py`）

- **根因**：`acquire_single_instance()` 在竞争失败时调用 `lock.release()`，`release()` 无条件删除共享的 `instance.json` 与锁文件，导致运行中实例丢失 owner PID；`wake_existing_instance()` 在 `target_pid is None` 时仅匹配窗口标题前缀 `Local AI Hub`，且跳过不可见窗口，于是命中标题以 `Local AI Hub ...` 开头的豆包对话窗口并调用 `ShowWindowAsync/SetForegroundWindow`，同时真正隐藏到托盘的 Local AI Hub 窗口无法恢复。
- **修复**：`SingleInstanceLock.release()` 仅在 `self.held` 为真时清理元数据，并且只删除仍属于本进程 PID 的 `instance.json`；`acquire_single_instance()` 失败分支只 `_close_fh()` 不调用 `release()`。新增 `_list_titled_windows()`（枚举所有顶层窗口，不要求可见）、`_process_image_basename()`（`QueryFullProcessImageNameW`）与纯函数 `_select_instance_windows()`：owner PID 存在时要求精确匹配，缺失时仅接受进程映像 `LocalAIHub.exe`；`wake_existing_instance()` 对匹配窗口执行 `ShowWindowAsync(SW_RESTORE|SW_SHOW)`、`BringWindowToTop`、`SetForegroundWindow`，并记录忽略的异进程同前缀窗口和实际唤醒日志。
- **回归测试（`tests/test_instance.py`）**：`test_contender_does_not_delete_owner_metadata`、`test_wake_selection_never_matches_foreign_title_prefix`、`test_wake_selection_with_owner_pid_requires_exact_pid`。
- **实机证据**：`docs/audit-v0.20.2/evidence/repro_wrong_wake.txt`（v0.20.1 复现：`instance.json` 被删、前台保持豆包）、`launch_desktop_timeline.jsonl`（45 秒启动时间线无新 Doubao 进程）、`installed_v0202_wake_verification.txt`（v0.20.2 覆盖安装后桌面/开始菜单/托盘三种路径验证、豆包进程数与 PID 不变）。

## v0.20.1 界面走查整改（社区布局 + 文案收敛）

- **社区卡片布局根因与修复（`desktop/motion.py`、`tests/test_v016_community.py`）**：`fade_in_slide` 对 layout 管理的卡片做 `QPropertyAnimation(pos)`，添加后布局尚未激活时目标位置为 `(0,0)`，动画结束回调 `_finish_enter` 再 `widget.move(target)` 永久覆盖布局位置，导致前 6 张卡片叠在 y=0、第 7 张落到约 804px；新增 `_layout_managed(widget)`，布局管理控件只做透明度淡入、不做 `pos` 位移动画，`_finish_enter` 仅在非布局管理时 `move`。回归测试 `test_community_cards_stack_tightly_after_fade_animation` 在 1440×900 验证 y 递增、相邻 gap -1..24、卡片高度 80..190、视口内 ≥4 张。
- **顶栏与导航（`desktop/main_window.py`、`tests/test_theme.py`）**：目录胶囊只显示「模型目录 v11」，完整版本/来源/更新时间放 tooltip，隐藏 `catalog_source_badge` 与重复 `mode_label`；`PAGE_META`/`SIMPLE_PAGE_META` 改人话；`navigate` 同步选中时临时关闭 `_nav_group` 独占，避免简单社区页无对应项时误高亮「模型下载」。
- **文案收敛（`community.py`、`settings.py`、`drama.py`、`providers.py`、`workbench.py`、`works.py`、`onboarding.py`、`dashboard.py`、`access_overview.py`、`scan.py`、`models.py`、`sync.py`）**：社区副标题/状态/通知/来源管理与 AI 讲解弹窗去「只读聚合 / 本地缓存 / 端点」；设置页社区与外部模型服务字段按钮人话化；漫剧 `PROVIDER_LABELS/HINTS` 与弹窗去「端点/适配器/模板包/绑定」；扫描/向导/模型库/在线更新/总览收敛「只读/缓存」表述。内部字段名与配置键不变。
- **走查修复与测试**：简单工作台 `_simple_not_ready_card` 标题改 `ElidedLabel` + stretch（修复 wrap 标题零宽导致卡片 226px）；移除简单工作台重复介绍卡、简单我的作品重复标题/刷新头；我的作品 `_sync_batch_btn` 空态/无选中禁用批量删除、简单模式隐藏；专业工作台无可用文本模型时优先选 chat 模型而非超分模型；onboarding 4 处水平布局 wrap 文本加 stretch；新增 `test_workbench_simple_not_ready_card_keeps_title_visible_and_compact`、`test_works_empty_state_disables_or_hides_batch_delete`，更新社区/主题/桌面既有断言。
- **真实窗口走查脚本（`scripts/ui_walk_v0201.py`）**：`QT_QPA_PLATFORM=windows` 启动真实窗口，复制真实数据目录到临时副本，支持 `--mode simple|complex --theme dark|light|both --size WxH --pages ... --settle --drama-settle --strip-drama --data-source`，截图后自动清理临时目录。

## v0.20.0 独立审计整改（P0/P1/P2）

- **漫剧工作流可执行化（`drama/workflow_graph.py` 新增）**：`detect_format` 识别 API/UI/未知；`ui_to_api` 支持普通节点与 `definitions.subgraphs` 单实例蓝图展开（读取外层 `widgets_values_named` 覆盖虚拟输入 `origin_id=-10`，支持 dict/list 两种 links 形态），复杂外层图继续走明确 boundary；`validate_api_graph` 区分运行时模板变量 `{{prompt}}`（非阻塞）与未解析占位符 `__CHECKPOINT__`（阻塞），报告 `errors / warnings / unknown_nodes / missing_models / placeholders / template_tokens / boundary`；`resolve_pack_graph` 支持 inline API 图、`workflow_ref` 本地相对/绝对路径、`model_fallbacks` 本机模型回退；`trial_run` 支持 dry-run 与实时 `/prompt` 提交（解析 HTTPError 响应体 node_errors，轮询 `/history/{id}` 判断 completed）。
- **内置包与绑定（`drama/data/workflow_packs.json`、`drama/providers.py`、`drama/service.py`、`desktop/pages/drama.py`）**：6 个内置包：关键帧 Qwen-Image、白模、资产 FLUX 使用内联标准核心节点 API 图（模板变量运行时填充）；视频绑定 `blueprints/Image to Video (MiniMax H3).json`，超分绑定 `blueprints/Upscale Video (SeedVR2 3B Int8).json`，并通过 `model_fallbacks` 在本机回退到已检测到的 H3 权重 / `seedvr2_7b_int8_convrot.safetensors`；配音走 `local_tts` 适配器（不走 ComfyUI 图）。`ProviderRegistry.bind_workflow` / `validate_workflow_ref` 把选中路径规范化为 ComfyUI 根相对路径（保存 `drama/workflow_bindings.json`），`capabilities()` 顶层附 `all_workflows` 解锁所有已发现工作流选择；`_comfy_capability` 在 `missing_models / placeholders / boundary / errors` 任一存在时不宣称 available。桌面绑定弹窗列出全部已发现工作流（推荐项标「推荐」），提供「校验 / 试运行」dry-run 报告。
- **本机 TTS 真实探测与配置（`providers.py`、`desktop/pages/drama.py`）**：`_tts_base_roots` 支持 `INDEXTTS_DIR/COSYVOICE_DIR` 环境变量 + 多盘符 `X:/AItools` + `~/AItools`；`_probe_tts_port` HTTP 探活；`voice.running` 仅来自真实端点/服务探测；`register_adapter("voice", name, {"engine": "local_tts", "base_url": ..., "project_path": ..., "start_command": ...})` 持久化；「配音设置」弹窗显示本地项目、权重、启动命令，提供「启动并检测」（隐藏后台进程 `cmd /c ...` + `hidden_subprocess_kwargs()`，3.5s 后重检）与「登记此端点」，端点不可达保持 available=false。
- **工作流扫描与启动参数（`lifecycle/services/workbench.py`）**：扫描 `user/default/workflows`、`user/default/subgraphs`、`blueprints`、`custom_nodes/*/example_workflows` 并带 `origin`；psutil 监听端口为空时回退 `netstat -ano -p tcp`（`hidden_subprocess_kwargs()`）与常见端口表；ComfyUI 启动参数支持 `comfyui_extra_args` 配置，便携 `python_embeded` 默认 `--reserve-vram 0 --use-sage-attention`。
- **删除保护与 API 令牌（`lifecycle/services/works.py`、`routes_works.py`、`routes_drama.py`、`drama/service.py`、`desktop/pages/works.py`、`desktop/pages/drama.py`）**：`preview_delete` 返回受影响文件/大小/`has_approved` 并签发一次性 `confirm_token`（绑定排序 ID 集合，TTL 600s，一次性消费）；`delete_works` 必须校验 token；含 approved 资产/角色的漫剧默认抛 `WorksApprovedDeleteBlocked`（HTTP 409），预览 `force_approved=True` + 删除 `force_approved=True` 才放行；桌面二次确认需勾选+输入项目标题；drama `DELETE /api/drama/projects/{id}` 走同一令牌闸门。
- **社区 AI 路径与安全（`lifecycle/services/community_ai.py`、`routes_community.py`、`desktop/pages/community.py`）**：配置改为 `data_dir / "community_ai.json"`（与缓存同目录），旧 `data/lifecycle/lifecycle/community_ai.json` 一次性迁移并改 `.bak`；缓存/哈希含 `source_id`；4 探针线程池并行；外部端点强制 https、拒绝内嵌凭据/环回/私有/保留 IP、重定向终态再校验、非流式 4KB 分块查 cancel；桌面新增「清除已保存 Key」；三路由统一 `CommunityError/SettingsError -> 400`；简单/专业文案「订阅源/地址」→「新闻来源/链接」。
- **诊断与迁移（`lifecycle/services/diagnostics.py`）**：`_redact_diagnostic_text/obj` 递归替换 hostname、data/logs/outputs/work/models/home 绝对路径及 Windows/UNC 路径；`migrate` 只在源目录存在关键文件时校验（全新空目录可迁移）；`_check_code_signing` 在 frozen 无 Authenticode 时输出诚实 warn（外部证书限制，信任根 Ed25519/SHA-256）。
- **测试与门禁**：新增/更新 `tests/test_v020_audit_fixes.py`（12 项）、`tests/test_v020_drama_workflow.py`（14 项）、`tests/test_v020_drama_discovery.py`（10 项）、`tests/test_v020_drama_deletion.py`（5 项）、`tests/test_v020_community_ai.py`（11 项）；`mypy src/local_ai_hub scripts` 152 文件 0 错（补 `generate_app_icon.py`、`instance.py`、`app_update.py` 等类型）；真实复测脚本 `scripts/verify_v020_drama_chain.py` 走隔离临时 `LAH_DATA_DIR`，实测发现 140 工作流/31 模型 → 启动 ComfyUI 0.46 → 绑定用户扁平工作流并 available → 绑定 H3/SeedVR2 蓝图并如实报告边界/缺失模型 → 解绑后 4 阶段内置包 available → `EmptyImage→SaveImage` 64×64 实时提交 completed → 停止后 8188 关闭，日志 `docs/audit-v0.19.0/_logs/v020-real-chain.log`。
- **发布与安装**：`scripts/publish_release.py` 新增 `--prune-github-releases --repo <owner/repo> --keep-releases N`（默认不触发）；`installer/LocalAIHub.iss` 安装后清理 `{app}\is-*.tmp`，卸载 `InitializeUninstall` 先 `taskkill /F /IM LocalAIHub.exe /T` 并在卸载后尝试删锁文件；`LocalAIHub.spec` excludes `mypy/mypy.ast_serialize`；`instance.py` 增加 `wake_existing_instance` 第二实例唤醒已有窗口并释放时删除锁文件。

## v0.19.0 漫剧环境发现、社区紧凑流与 AI 总结

- **ComfyUI 自动发现（`lifecycle/services/workbench.py`）**：`comfyui_status()` 新增 `models / model_count`；`_candidate_comfyui_ports()` 返回配置端口优先 + psutil 本机监听端口 + 常见 8188/8189/8190/8000/8088/8888/7860（最多 28 个）；`_running_comfyui()` 用 `ThreadPoolExecutor(max_workers≤12)` 并行探测 `/system_stats`（配置端口 0.8s、其余 0.45s，遵守 `LAH_DISABLE_NETWORK`），按候选顺序选第一个可用端口；`_comfyui_workflow_files()` 额外收录 `custom_nodes/*/example_workflows/*.json`（相对 root 带 `custom_nodes/` 前缀）；`_comfyui_model_files()` 扫描 `models/` 下 ≥16MB 的 safetensors/ckpt/pt/pth/gguf/onnx/bin（最多 80）。整机全能力检测约 1.7s（旧实现重复探测 5 次约 67s）。
- **能力报告（`drama/providers.py`）**：`capabilities()` 对 ComfyUI 状态只取一次并传给 `_comfy_capability(kind, comfy)` / `_voice_capability(comfy)`；新增 `_classify_workflow(rel, payload)`（文件名优先：h3-motion/minimax/fl2va/ref2va→video、seedvr/upscale/超分→upscale、indextts/cosyvoice/tts→voice、whitebox/白模→whitebox、qwen/flux/出图/资产/post1→keyframe，避免 H3 示例因节点含 Qwen 被误判 image）、`_comfy_workflows_by_stage`、`_models_by_stage`、`_detect_local_tts()`（`~/AItools/IndexTTS`、`CosyVoice` 及 home 候选）、`_probe_local_llm()`（并行 0.55s 探测 Ollama 11434 / LM Studio 1234 / llama.cpp 8080 / vLLM 8000，返回 OpenAI 兼容记录，`_detect_llm` 在已保存端点 / 工作台模型之后追加）。能力项附 `installed / running / root / url / can_autostart / workflows_found / models_found / local_projects / environment`；已安装未运行显示「已找到本机 ComfyUI…服务还没启动…无需重新下载」；运行但无可执行 pack 保持 `available=false` 并提示「尚未绑定」；已有 pack 才 `available=true`。
- **简单准备卡（`desktop/pages/drama.py`）**：`_render_simple_prep(card)` 渲染一句总览 + 每个缺失 kind 一行（写故事 / 生成画面 / 分镜草稿 / 生成镜头视频 / 配音与音效 / 画面变高清 / 合成成片；状态：已就绪 / 已找到，需选一下工作流 / 已安装，未启动 / 已安装，服务未启动 / 还需要准备）；技术 detail/hint 放入可展开「查看详情」；`_simple_prep_action(missing)` 有 `can_autostart` 时后台 `run_task(workbench.enter_comfyui)` → 成功后 `providers.invalidate()` + `reload(quiet=True)`，否则 `_navigate_prep(first_kind)`；`_wz_render_form` 不再放旧的「去准备环境 / 先用预览体验一下」，只留次级「先看看预览效果」，没有缺失项时显示「一键生成」。
- **社区 AI 总结服务（`lifecycle/services/community_ai.py`）**：默认配置 `{mode:"auto", external_enabled:false, external_base_url:"", external_model:"", external_api_key:"", local_base_url:"", local_model:"", timeout_seconds:30}`；配置 `paths.data_dir/lifecycle/community_ai.json`（v0.20.0 已修正为 `data_dir/community_ai.json` 并迁移旧双层文件）、缓存 `paths.data_dir/community_ai_cache.json`；`CommunityAIService(container)` 提供 `config() / save_config(patch) / public_config() / discover_local() / resolve_backend() / summarize(item, on_chunk, cancel_event, force) / clear_cache() / cache_size()`；`public_config` 只返回 `has_api_key / external_api_key_masked`，`save_config` 日志打 `config.redacted`；`summarize` 缓存键 `content_hash(url+title+summary):provider:model`，仅正常完成写缓存，取消抛 `SummaryCancelled("已停止生成")` 且不缓存；支持 `/chat/completions` stream SSE 与普通 JSON；外部 `external_enabled` 默认 false，仅显式启用且 base+model 齐全才解析为 external；`CommunityService.__init__` 挂 `self.ai = CommunityAIService(container)`。
- **社区桌面（`desktop/pages/community.py`）**：`_limit=20`、`_load_more +20`；`_item_card` 固定高度（标题 `_truncate(64)` + maxHeight 48、摘要 `_truncate(110)` + maxHeight 40）、`_TitleLink` 主题感知可点击标签点击打开原文；`_open_ai_summary` 打开独立 `CommunityAISummaryDialog`（后台 daemon 线程 + `queue.Queue` + 50ms QTimer 轮询流式；停止 / 重新生成 / 复制 / 收起；外部首次 `QMessageBox` 确认；无配置引导；`on_open_settings` 仅专业模式提供）；`CommunityAISettingsDialog` 专业模式配置来源 / 模型 / 外部 API / 超时 / 检测 / 清缓存；`SourceManagerDialog(simple=True)` 人话化并隐藏 RSS/Atom 徽章与导入导出；`_render_status` 修复两个 wrap 标签在 HBox 宽度 0 的问题（加 stretch 1）。
- **测试**：`tests/test_v019_drama_discovery.py` 6 项、`tests/test_v019_community_ai.py` 9 项（15 passed）；更新 `tests/test_drama_wizard.py` 旧按钮文案断言；`test_v016_community.py` / `test_drama_pipeline.py` / `test_v018_design_system.py` 等回归通过。

## v0.18.0 暖色设计系统与默认浅色

- **主题令牌（`src/local_ai_hub/desktop/theme.py`）**：`LIGHT` / `DARK` 保持 143 个 token 键集合一致；新增 `DEFAULT_THEME = "light"`、`SPACING_SCALE = (4, 8, 12, 16, 24, 32)`、`RADIUS_SCALE = {"sm": 8, "md": 10, "lg": 12, "xl": 16, "pill": 15}`、`TYPE_SCALE`（pageTitle 26 / heroTitle 24 / h2 15 / h3 13 / body 13 / muted 12.5 / small 11.5 / kpi 26）。浅色暖米白 `bg #f6f2ea` / `card #fffdf8` / `border #e2d9cb` / `fg #2b2621` / `accent #9c5634`；深色暖炭 `bg #181614` / `card #211e1a` / `border #302b25` / `fg #ece6dc` / `accent #cb8f68`。`brand_*` 保持与浅色图标一致。
- **QSS 体系**：卡片 16px、扁平卡 12px、按钮 / 输入 / 导航 10px、小控件 8px、胶囊 15px 圆角；1px 柔和边框；导航选中为 3px 左侧 accent 条 + 柔和底；主按钮 / 危险按钮 700 字重；菜单 / Toast / ToolTip / 表格 / 滚动条统一；页面内不再硬编码颜色，全部由 `COLORS` / `tier_color()` / `accent_for()` 派生。`_TIER_LIGHT_MAP` / `_TIER_DARK_MAP` 将旧霓虹 tier 色映射为低饱和语义色。
- **默认浅色与持久化解析**：`lifecycle/services/settings_service.py` 中 `UI_THEMES = ("light", "dark")`、`DEFAULT_UI_THEME = "light"`；`theme.read_persisted_theme(settings_file: Path | str | None)` 读取 JSON `ui.theme`（缺失 / 损坏 / 非法返回 `light`，保存的 `dark` 原样返回，异常吞掉）；`desktop_app._run_gui` 在首次 `apply_theme` 前调用并将结果传入，避免启动闪烁；`main_window` 默认 `_theme = DEFAULT_THEME`，设置页主题下拉 `["light", "dark"]`。
- **版式归一化**：`main_window` 顶栏 64px，`topTitle` / `navScroll` / `pageStack` 走 QSS；`widgets.py` 的 `Card` / `StatCard` / `ScrollPage` / `page_header` / `section_header` / `info_grid` / chips 与各页面 margins / spacing 统一到 4/8/12/16/24 栅格；`dashboard.TierSummaryCard` 顶部色条改 36×3 左对齐。
- **测试**：`tests/test_theme.py` 与 `tests/lifecycle/test_settings_theme.py` 适配暖色 / 默认 light（33 passed）；新增 `tests/test_v018_design_system.py` 9 项（暖色与刻度、无霓虹 / 高饱和 token、源码无硬编码颜色、WCAG 对比度、默认浅色与 `read_persisted_theme`、新窗口浅 / 深色、QSS 体系、专业 / 简单模式关键页面浅深色 smoke 与内联 token 色检查）。


## 1. 环境准备

- Python 3.11–3.13（开发机使用 3.12）
- Windows 10/11 或 macOS/Linux；扫描 ComfyUI/llama.cpp/NVIDIA 的路径在 Windows 上体验最完整，其他平台自动降级
- 可选：Git、Node.js（仅用于未来前端工程化，当前静态前端不需要）、Docker

```powershell
# Windows PowerShell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

```bash
# macOS / Linux
python3 -m venv .venv && source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

依赖以 `pyproject.toml` 为单一来源；`uv.lock` 固定官方 PyPI（`https://pypi.org/simple`）的可复现解析（可用 `uv sync --extra dev` 代替上面的 pip 安装，CI 仍使用 pip + requirements-dev.lock）。更新锁文件用 `uv lock --default-index https://pypi.org/simple` 后执行 `uv export --frozen --extra dev --no-hashes --output-file requirements-dev.lock`；`python scripts/check_locks.py` 校验官方索引与两份锁文件版本一致。

## 2. 运行与调试

```bash
# 启动服务和深色控制台
local-ai-hub serve --port 8765 --log-level debug

# 不安装包也可以从源码运行
$env:PYTHONPATH="src"; python -m local_ai_hub serve   # PowerShell
PYTHONPATH=src python -m local_ai_hub serve           # bash
```

调试建议：

- 用 `python -m local_ai_hub --data-dir .local-ai-hub-dev serve` 或 `python -m local_ai_hub serve --data-dir .local-ai-hub-dev` 把运行时数据固定到仓库内（已在 `.gitignore` 屏蔽）。
- `GET /docs`、`GET /redoc` 可直接调 API（Swagger UI / ReDoc 资源自托管在 `static/vendor/`，不访问外部 CDN；`static/vendor/*` 与 `py.typed` 已包含在 wheel/sdist 包数据中，`VENDORED.md`、两个 `.LICENSE.txt` 与 `scripts/vendor_manifest.json` 记录版本/来源/SHA256，`python scripts/check_vendor.py` 在 CI 与 Release 中校验；v7 起不再随包附带空节点 ComfyUI 工作流文件）；`GET /api/v1/hardware?refresh=true` 会跳过 45 秒缓存（`HubService` 的硬件/环境探测带 single-flight 锁与返回深拷贝，扫描与档位缓存也有线程锁；档位结果按显式依赖 `catalog.version / hardware.captured_at / hardware_revision / scan.scanned_at / config_revision / env_revision / installed_signature` 缓存）。硬件与工具链探针并行执行。
- 前端是纯静态文件，改完刷新浏览器即可；若浏览器缓存了 `app.js`，用 `Ctrl+F5`。
- 模拟无 GPU 机器：在测试里构造 `hardware` dict，或在单元测试中传自定义 `hardware` 给 planner，不要改全局。

## 3. 测试与代码质量

```bash
ruff check .
ruff format --check .
mypy
pytest -q
# 与 CI 一致（覆盖率门禁 ≥85%，CI 还设置 LAH_DISABLE_NETWORK=1）
pytest -q --cov-branch
# 与 CI 一致（分支覆盖率门禁 ≥85%，CI 还设置 LAH_DISABLE_NETWORK=1）
pytest -q --cov=local_ai_hub --cov-branch --cov-report=term-missing --cov-fail-under=85
```

测试必须离线、快速（目标 < 30 秒）且不触碰真实用户目录：

- 用 `AppPaths.resolve(data_dir=tmp_path)` 创建临时运行时目录；
- 用 `HubService(paths=paths)` 注入；`tests/test_api.py` 的 fixture 会用
  `monkeypatch` 把 `local_ai_hub.service.detect_hardware` / `detect_environment`
  替换为固定夹具，不会触发真实的 `nvidia-smi` / PowerShell / git / node / docker 探测；
- `tests/conftest.py` 的 `_isolate_env` 会清理 `SUPABASE_*`、`LAH_MODEL_ROOTS`、
  `LAH_TOOLS_ROOT`、`COMFYUI_DIR`、`LLAMA_CPP_DIR`、`LAH_DISABLE_NETWORK`、
  `LAH_ALLOW_CUSTOM_SUPABASE`、`LAH_ALLOW_CUSTOM_GITHUB`、`LAH_ALLOW_CUSTOM_UPDATE_HOST`、
  `LAH_CATALOG_*`、`LAH_GITHUB_*`、`LAH_APP_UPDATE_*`、`SUPABASE_SECRET_KEY` /
  `SUPABASE_SERVICE_ROLE_KEY` / `SERVICE_ROLE_KEY` 等环境变量，避免宿主机配置渗入测试；
- v0.12.1 主题测试（`tests/test_theme.py` / `tests/lifecycle/test_settings_theme.py`）：离屏 Qt（`QT_QPA_PLATFORM=offscreen`，`tests/test_theme.py` 内自建 session `qapp` 并在 teardown 仅当 `QApplication.instance()` 存在时恢复 `dark`，autouse 设 `LAH_SKIP_ONBOARDING=1`）校验 `DARK`（原黑底白字值逐字保持）/`LIGHT` 令牌集合一致、QSS 模板渲染无 `$` 残留、WCAG AA 对比度、浅色 tier 映射与 `accent_for`、`desktop/` 除 `theme.py` 外无 `#hex`/`rgba(...)` 硬编码、`apply_theme` 原地更新 `COLORS`/QSS/QPalette、侧栏精简与顶栏模式/目录胶囊/主题按钮、顶栏切换主题即时生效并持久化 `ui.theme` + 重启恢复 + 设置页下拉同步、Dashboard/档位页 `on_theme_changed` 重建；服务层测试为纯 Python（默认 `dark`、`set_theme`、`update({"ui":...})` 合并、非法值拒绝且不写存储、未知键 / 非对象 / 损坏值容错）。修改 `theme.py` 令牌时必须同步 `DARK`/`LIGHT` 两套键集合并保持对比度测试通过；新控件禁止写死颜色，一律走 QSS 令牌或 `COLORS`/`tier_color()`/`accent_for()`。
- v0.12.0 在线更新测试（`tests/test_online_update.py` / `tests/test_app_update.py` / `tests/test_publish_release.py`）全部离线：用 `httpx.MockTransport` 或 monkeypatch `service.SupabaseCatalogClient` / `GitHubCatalogClient` + 本地文件模拟远端，绝不真实联网下载目录、模型或更新包；桌面测试通过 fake `service.app_update_status / check_app_update / download_app_update / install_app_update` 驱动更新横幅与更新卡片；`LAH_DISABLE_NETWORK=1`（CI 与 `tests/test_desktop.py` 默认）下 GitHub 目录源与软件更新下载也必须直接拒绝；
- `pyproject.toml` 已设置 `addopts = "-ra --import-mode=importlib"`，即使 `tests/` 没有 `__init__.py`、父目录存在同名测试文件，也能从任意工作目录稳定收集；
- 测试注入 `create_app(service=...)` 后请使用 `TestClient(app, base_url="http://127.0.0.1:8765")`（默认的 `http://testserver` 会被 Host 白名单按预期拒绝为 400）；
- 用 `httpx.MockTransport` 模拟 Supabase 响应，不请求真实网络；需要构造客户端的测试先清掉 `LAH_DISABLE_NETWORK`，并另写用例验证该开关开启时客户端直接拒绝；
- 扫描测试在 `tmp_path` 构造合成目录，必要时 monkeypatch `scanner.MIN_WEIGHT_BYTES`，不要依赖某个固定盘符目录是否存在；
- 本机路径只放 `~/.local-ai-hub/local_overrides.json`（见 `examples/local_overrides.example.json`），不要把作者机器路径写进源码、目录数据或测试默认值。

CI（`.github/workflows/ci.yml`）：支持 `workflow_dispatch`，在 Ubuntu 上 Python 3.11/3.12/3.13 执行 `scripts/check_version.py`（无 tag 模式校验 pyproject 与 config，PR 也跑）、`python scripts/check_vendor.py`（3.12 校验 vendor 哈希与许可证清单）、`python scripts/check_locks.py`（3.12 校验 uv.lock 官方 PyPI 与 requirements-dev.lock 一致）、`ruff check .`、`ruff format --check .`、`mypy`（检查 `src/local_ai_hub` 与 `scripts`）、`node --check src/local_ai_hub/static/app.js`（Python 3.12 矩阵）、PR 目录版本检查与带分支覆盖率门禁（`--cov-branch --cov-fail-under=85`）的 `pytest`，并设置 `LAH_DISABLE_NETWORK=1`；另有一个最低依赖版本 job（Python 3.12，固定 `fastapi 0.116.0 / starlette 0.46.2 / httpx 0.28.1 / pydantic 2.11.7 / uvicorn 0.30.0 / psutil 6.0.0`，验证声明下界）；另有 `windows-latest` 与 `macos-latest` 冒烟 job（macOS hosted runner 排队时间长，macOS job 只在 PR 与 `workflow_dispatch` 运行，不重复阻塞 main push；CI 配置了按 ref 的 `concurrency` 与每 job `timeout-minutes: 30`）；Python 3.12 会把 `examples/custom_hardware_plan.py` 的输出作为 CI artifact 上传（仓库不再跟踪生成的 JSON）。依赖只维护 `pyproject.toml` 一处，`requirements.txt`/`requirements-dev.txt` 仅用 `-e .` / `-e .[dev]` 引用它；`uv.lock` 固定解析结果，`requirements-dev.lock` 由 `uv export --frozen --extra dev --no-hashes` 生成并供 CI 用 `pip install -r requirements-dev.lock` 安装精确版本（需要 `uv sync --extra dev` 时使用）。`release.yml`（Build Artifacts，`workflow_dispatch`）同样先跑版本一致性检查、`check_vendor.py`、`check_locks.py`、`ruff check .`、`ruff format --check .`、`mypy`、带 ≥85% 分支覆盖率门禁的 `pytest` 与 `twine check`，随后在全新 venv 安装构建出的 wheel 做冒烟检查（`model_catalog.json`、`tiers.json`、`static/index.html`、`static/vendor/swagger-ui-bundle.js`、`static/vendor/VENDORED.md`、`py.typed` 是否存在），全部通过后仅上传 workflow artifacts（`python-package-dist`），不会自动创建 GitHub Release；带签名安装包的正式 Release 由本地签名发布流程统一上传。所有 GitHub Actions 均固定到 commit SHA，并配置 Dependabot 每周更新。

## 4. 代码约定

- Python：类型标注 + `from __future__ import annotations`；模块级常量大写；不引入隐式全局状态（缓存集中在 `HubService`）。
- 错误处理：探针类函数吞掉单点异常并返回降级值；业务错误抛 `CatalogError` / `TierConfigError` / `SupabaseError`；API 层转 `HTTPException`。
- 扫描器**只读**：禁止 `unlink/rmtree/move/rename`。
- 前端：不引入构建链；动态 HTML 必须 `esc()`；状态集中 `state`；网络请求统一 `api()`。
- 提交信息：`feat: ...` / `fix: ...` / `docs: ...` / `test: ...` / `chore: ...`，一次提交只做一件事。

## 5. 新增一个模型（目录维护）

1. 编辑 `src/local_ai_hub/data/model_catalog.json`：
   - `version` +1，更新 `updated_at`，在 `changelog` 记一行；
   - 在 `models` 追加完整条目（参考现有模型，22 个必填字段缺一不可）；
   - 选定 `category`、`runtime`、`tier_tags`；社区估算体积标注为估算，官方数据标注来源；
   - 本机已有模型加 `local_match.patterns`（要求每个 pattern 都能命中一个文件/路径；尽量使用独特文件名；Ollama 条目额外按 `model:tag` 与 manifest 相对路径匹配，可同时声明 `downloadable: true`）；其他用户可在 `local_overrides.json` 的 `local_match` 中用自定义文件名覆盖；
   - 写 `deploy`（ollama / llama.cpp / comfyui / python）；ComfyUI 条目只需 `workflow` 为 snake_case id，可选结构化 `download: {repo, file, dest}`（不要用 `note` 自由文本当下载目录），不再新增占位 JSON 文件；llama.cpp 可用 `filename` 指定精确 GGUF 文件名；python 可下载条目用 `download: {repo, file, include?}` 指定完整文件清单；`validate_catalog` 仍校验可选字段类型；
   - `source_url` 必须可核验的一手官方或托管页面（HTTPS；内置目录已不使用 `local://`，远程快照还要求域名属于受信任列表），找不到可靠来源就不要编造第三方博客链接；
2. 如需让它在某档位优先，将它加入 `tiers.json` 的 `preferred[category]`（可多个，按顺序）；否则它仍会按 fit + `quality_score` 参与竞争。干净机器可下载条目不足时优先补充可下载模型，而不是把本机专属条目排进首选。
3. 本地验证：

   ```bash
   local-ai-hub scan
   local-ai-hub tiers --tier extreme
   pytest -q
   ```

4. 发布到 Supabase（若已配置）：`python scripts/publish_catalog.py --dry-run` 后去掉 `--dry-run`。

## 6. 新增/调整一个档位

- `tiers.json` 的档位顺序被 `load_tiers()` 固定为 `easy/balanced/hard/extreme`；新增档位需同时更新 `TIER_ORDER`、后端 `pressure_percent` 压力值计算（`pressure_label="档位固有压力"` / `pressure_basis="tier_budget"`）、前端渲染与文档（前端不再维护 `meterMap` 假数据）。
- 调整预算时注意几个变量互相制约：`ram_offload_gb`（最多借多少内存；规划基准是稳定的总内存 `ram_planning_gb`，实际取 `min(budget, ram_planning - reserve)`，`reserve = max(reserve_ram_gb, 系统预留下限：Windows 4 / macOS 3.5 / Linux 3 GB)`，当前可用内存只用于低内存警告）、`vram_cap = max(0, vram - 0.75)`（预留桌面/驱动占用）、`disk_stream_gb`（是否允许 SSD 流式：按「下载后状态」判断，`download_size = installed ? 0 : size * 1.05`，`disk_known` 由探测结果决定，未知磁盘容量时跳过 `disk_ok` 限制（不再当成 0 GB），`disk_ok = !disk_known || disk_free - download_size >= 8`；流式容量 `disk_stream = min(budget, size)` 且仅在 `disk_ok` 时启用；未安装模型 `disk_ok=False` 在任何档位都判 `insufficient`，已安装模型在 `disk_free >= 8GB` 时 fit 不随空闲空间下降而恶化）、`max_model_size_gb`（档位定位/意图护栏，**不随显存放大**：24GB 卡上 easy=9 / balanced=12 仍会挡住 12GB 大模型，而 hard=28 / extreme=80 正常接纳；超限原因写「超出档位定位上限」，fit 带 `tier_size_cap_gb`）。`reference_vram_gb / reference_ram_gb` 只用于低配警告，不封顶实际显存；纯 CPU 机器自动忽略卸载与磁盘流式，并按规划内存驻留与 9GB 体积上限评估。`summary.planning_basis` 必须保留，CLI/UI 都会展示；`summary.disk_budget` 汇总整档下载体积（未安装条目计入 1.05 冗余）+ 最大页面文件需求并与目标盘剩余空间比较，`estimated_download_gb` 同样按 1.05 计算，`total_model_size_gb` 对已安装首选使用实际 `local_size_gb`；`disk_budget.disk_known` 暴露磁盘容量是否已知。候选排序在非 `extreme` 档先比较 residency（`ideal/good/tight` 优先于 `extreme` SSD 流式），同层再按 `preferred` 排名 / fit / 编辑打分；`extreme` 档保留策划的流式首选。
- 改完后跑 `pytest -q`，并用 `local-ai-hub tiers` 检查四档位覆盖与警告是否符合预期。

## 7. 项目准入门槛（PR Checklist）

- [ ] `ruff check .`、`ruff format --check .` 与 `mypy` 通过（与 CI 完全一致，不要只跑子目录）
- [ ] `pytest -q` 全绿；改动核心逻辑时本地跑 `--cov=local_ai_hub --cov-fail-under=85`
- [ ] 新增/修改接口有对应 API 与安全边界测试（跨源写拒绝、Host 校验、路径白名单）
- [ ] 新增模型通过 `validate_catalog`，并填写真实 `source_url` 与许可证；`release` 使用 `YYYY-MM`；ComfyUI `workflow` 为 snake_case id；可选字段（`tags` / `description` / `badge` / `requires_pagefile_gb` / `changelog` / `deploy`）类型也需通过校验
- [ ] 前端 `node --check src/local_ai_hub/static/app.js` 通过
- [ ] 不提交任何权重、缓存、`.env`、私钥或真实用户路径
- [ ] 用户可见文案为中文、深色模式对比度达标
- [ ] 如改变档位策略/目录版本，更新文档与 `changelog`

## 8. 发布流程

1. 更新 `pyproject.toml`、`src/local_ai_hub/config.py` 的 `APP_VERSION`、`LocalAIHub.version.txt` 与 `uv.lock` 中的本地包版本（当前 `0.13.2`）。
2. 本地 `scripts/build_dist.ps1` 或 `python -m build` 验证 sdist/wheel（确认 `data/*.json`、`static/vendor/*`（含 `VENDORED.md` 与 `.LICENSE.txt`）和 `py.typed` 入包；不再有 `data/workflows/`）。
3. 打标签并推送：`git tag vX.Y.Z && git push origin vX.Y.Z`；`python scripts/check_version.py vX.Y.Z` 会校验 tag、`pyproject.toml`、`config.APP_VERSION`、`LocalAIHub.version.txt` 与 `uv.lock` 本地包版本一致（不带 tag 参数时跳过 tag 校验，PR CI 每次都会运行）。
4. `.github/workflows/release.yml`（Build Artifacts）先执行版本校验、`check_vendor.py`、`check_locks.py`、`ruff check .`、`ruff format --check .`、`mypy`、带覆盖率门禁的 `pytest`、`python -m build`、`twine check dist/*`、wheel 安装冒烟，全部通过后上传 workflow artifacts，不创建 Release；正式 Release 由本地签名构建并上传全部安装包与校验资产。
5. 新增/修改测试注意覆盖损坏配置（如 `{"supabase": ["oops"]}`、非 UTF-8 字节的 `local_overrides.json` / `remote_catalog.json` / `settings.json`）、带空格/引号/括号/逗号/中文紧贴路径脱敏、中文斜杠 prose 不被脱敏误伤、用户主目录脱敏为 `<用户目录>`、Ollama 目录显式加入 `model_roots` 与共享 blob 多 tag、ComfyUI 形态根目录下通用模型保底扫描、`~` 路径展开、远程 `deploy.comfyui.note` 换行注入拒绝、远程 `llama_cpp.args` 白名单、`release`/`workflow` 尾随换行拒绝、Supabase URL 端口校验、未知磁盘容量、低配 hard 档排序、旧目录 NEW 抑制、扫描截断原因、macOS/Linux DRM 探测与 `check_vendor`；日志相关断言使用 `caplog`，不要假设 stderr 为空。

### 8.1 安全构建 / 签名 / 发布（v0.12.7）

安全模型、防护分层与边界见 [`SECURITY.md`](SECURITY.md)；本节记录构建与签名链路。

- **密钥存放**：发布签名私钥与授权私钥保存在本地 `secrets/`（`release_ed25519.key`、`license_ed25519.key`，已 gitignore），绝不打包进 EXE、绝不提交；客户端仅内嵌公钥（`src/local_ai_hub/security/trusted_keys.py`）。密钥轮换可通过 `LAH_TRUSTED_RELEASE_KEYS` / `LAH_TRUSTED_LICENSE_KEYS` 环境变量追加信任公钥（测试 / 轮换用）。
- **核心模块原生编译（可选但默认）**：`scripts/build_native_security.ps1` 用 Nuitka 4.4.4 `--module` 把 `security/integrity.py` 编译为 `integrity.cp314-win_amd64.pyd`；Nuitka 缺失时 `build_desktop.ps1 -AllowNativeFallback` 可降级纯 Python。
- **两遍安全构建（v0.13.0 onedir）**：`scripts/build_desktop.ps1` 流水线——① 可选 Nuitka 编译核心模块；② PyInstaller 第一遍生成 onedir `dist\LocalAIHub\LocalAIHub.exe` + `_internal`；③ `release_security.py build-manifest --onedir-root dist\LocalAIHub` 生成并签名多文件清单（覆盖 EXE、Qt/Python/VC runtime DLL、`integrity*.pyd`、`base_library.zip` 等 16 个关键文件，清单本身除外）；④ PyInstaller 第二遍把清单嵌入 `_internal\local_ai_hub\data`；⑤ 第二遍会重写 EXE 与 `base_library.zip`，因此收尾时再次针对最终目录生成清单并原地覆盖 `_internal\local_ai_hub\data\integrity_manifest.json(.sig)`，保证安装后 `--security-status` 校验通过。无本地私钥时退回单遍未签名构建（开发 / 分叉场景）。
- **安装器构建（Inno Setup，A/B 选型）**：`scripts/build_installer.ps1` 调用 ISCC 编译 `installer\LocalAIHub.iss`（UTF-8 BOM）→ `dist\LocalAIHub-Setup-<ver>.exe`。对比 NSIS（`installer\LocalAIHub.nsi`，仅作 A/B 对照，不进入主发行）：Inno 构建 20.9s / 40.9MB，NSIS 44.7s / 40.0MB；两者安装后约 123–128MB、onedir 冒烟 11.3–11.5s、无 `_MEI*` 临时解压残留；Inno 具备自定义数据目录页、卸载数据询问、所有用户安装与更强注册表/快捷方式管理，故选 Inno。工具通过 winget 正规安装（`JRSoftware.InnoSetup`、`NSIS.NSIS`）。
- **发布产物（v0.13.0）**：`scripts/release_security.py make-release-assets --exe dist\LocalAIHub-Setup-<ver>.exe --asset-name "LocalAIHub-Setup-{version}.exe"` 产出 `LocalAIHub-Setup-<ver>.exe`、`.exe.sha256`、`.exe.sig`、`.integrity.json`、`.integrity.json.sig`、`.pubkey`；单独命令：`keygen` / `show-public-key` / `build-manifest` / `sign-file` / `verify-file` / `verify-manifest`。
- **发布校验步骤**：打包前 `check_version.py` 版本一致；`verify-file` 校验 Setup `.sig`；`verify-manifest` 校验清单签名与文件哈希；`LocalAIHub-Setup-<ver>.exe /VERYSILENT /DIR=... /DATADIR=...` 安装后运行 `LocalAIHub.exe --security-status` 与 `--smoke-test` 复核。客户端侧可对照 `.pubkey` 与 `.sha256` 独立验证安装包。
- **构建环境隔离（Qt / ICU）**：`scripts/build_desktop.ps1` 在调用 PyInstaller 期间把 PATH 收敛为 Windows 系统目录，`LocalAIHub.spec` 过滤来自外部 PATH 的 ICU / OpenSSL / UCRT / API-MS DLL。否则 Anaconda 等目录的旧 `icuuc.dll` / `icudt73.dll` 会被打进 onefile 根目录，遮蔽 Windows 11 自带的 `System32\icuuc.dll`，冻结版 QtCore 会报「找不到指定的程序」。
- **后台子进程无窗口规范（v0.13.1）**：所有后台 `subprocess.run/Popen/check_output` 必须通过 `local_ai_hub.winproc.hidden_subprocess_kwargs()` 获取 Windows 参数（`CREATE_NO_WINDOW` + `STARTUPINFO(STARTF_USESHOWWINDOW, SW_HIDE)`；后台/更新脚本加 `CREATE_NEW_PROCESS_GROUP`）；禁止 `DETACHED_PROCESS`（与 `CREATE_NO_WINDOW` 互斥）、`shell=True`、`os.system/os.popen/startfile`。周期/轮询路径必须使用纯 HTTP/API/内存读取，不能启动可见 cmd/PowerShell；`tests/test_windowless_v0131.py` 含运行时断言与 AST 源码审计，新增子进程调用若未接入 helper 会直接失败。

- **更新签名与安装包更新（v0.13.2）**：GitHub Release 的软件更新资产为 `LocalAIHub-Setup-<ver>.exe`、`.exe.sig`、`latest.json`、`latest.json.sig`（共 8 个资产）；发布命令示例：
  ```powershell
  .\.venv\Scripts\python.exe scripts\release_security.py make-release-assets `
    --exe dist\LocalAIHub-Setup-0.17.0.exe --asset-name "LocalAIHub-Setup-{version}.exe" --version 0.17.0 `
    --out-dir dist\release --private-key secrets\release_ed25519.key `
    --notes-file docs\audit-2026-12-22\_logs\release_notes_v0.13.2.md `
    --min-version "" --mirror-url https://cdn.example.com/lah/LocalAIHub-Setup-0.17.0.exe
  ```
  `latest.json` 使用与 EXE 相同的 Ed25519 域（`lah-release-sha256-v1:` + SHA-256，签原始字节），`latest.json.sig` 为 detached 签名；发布脚本会自检 `latest_signature_valid`，校验失败返回非 0。客户端 `check_app_update` 的优先级：`LAH_APP_UPDATE_MANIFEST_URLS`（最多 8 个候选）> `LAH_APP_UPDATE_MANIFEST_URL` > `settings.online.app_update.manifest_urls`；按顺序拉取 `latest.json` + `latest.json.sig`，先验签再解析，首个成功即采用；全部失败才回退 Supabase / GitHub，并保留原有 TTL 缓存。
- **安装后健康检查与自动回滚（v0.13.2）**：`desktop_app.py --health-check [--data-dir]` 无界面检查数据目录可写、PySide6/主窗口/服务模块可导入、完整性/授权状态，输出 JSON 并写 `<data_dir>/updates/health_check.json`（失败退出码 4）。`build_apply_setup_script` 生成隐藏批处理：等待进程退出 → robocopy 备份 `install_dir` 到 `<data_dir>/updates/rollback/previous`（`/XD` 排除 data/cache/logs/updates）并 `attrib +h` → 写 `pending.txt` → 静默 Setup (`/LOG=<data_dir>/updates/installer.log`) → 隐藏运行 `--health-check`（PowerShell `Start-Process -WindowStyle Hidden` + `WaitForExit(45000)` + `Kill` + 124 超时）→ 成功删 `pending.txt`/备份并 `start "" /B` 重启新版；失败/超时 `goto failed` robocopy 恢复并重启旧版，日志写 `apply_update.log`。批处理用 `(goto) 2>nul & del "%~f0" >nul 2>nul & exit /b N` 保持退出码并自删除；`pending_update_recovery()` 解析 `pending.txt`，若当前版本 < 目标版本则返回中文恢复提示（`recovery_notice`），>= 目标版本则自动清理。
- **断点续传（v0.13.2）**：`_download_with_curl` 对已有 `.part` 先调用 `_resolve_download_target(resume_from=..., allow_custom_hosts=...)` 校验 206/Content-Range；curl 加 `-C -`，保留 `--speed-time 30`、`--speed-limit 8192`、`--max-time 1800`；`_download_with_httpx` 用同样的 Range/206/重启/重试语义。服务器忽略 Range（200）、416、范围不匹配、大小不一致时清理 `.part` 从头重下一次；外层 `download_app_update` 对 SHA-256 不一致清理并重试一次；瞬断保留 `.part` 供下次续传。签名清单候选的 `download_urls` 按顺序镜像回退；SHA-256 + Ed25519 签名均通过后才 `os.replace` 为最终安装包。
- **测试**：`tests/test_update_v0132.py` 覆盖 manifest 配置优先级/验签/多源回退/中文错误/最低版本/CDN 镜像/`.part` 续传/Range 忽略/416/哈希重试/curl 续传/健康检查 CLI/批处理成功/失败/超时/Setup 失败回滚实跑/中断恢复与清理；`tests/test_windowless_v0131.py` AST 审计确保新增子进程调用接入 `hidden_subprocess_kwargs()`（隐藏健康检查通过 PowerShell 隐藏窗口参数执行）。
- 旧版 v0.12.8 不会自动使用 Setup；v0.13.0+ 安装版自动静默覆盖；源码/便携模式仅给出手动运行 Setup 的指引。

## 9. 参考实机开发注意

- 版本号需要四处保持一致：`pyproject.toml`、`src/local_ai_hub/config.py` 的 `APP_VERSION`、`LocalAIHub.version.txt` 与 `uv.lock` 中的本地包版本（前端版本由 `/api/v1/dashboard` 的 `app.version` 运行时注入，不再硬编码）；`scripts/check_version.py` 统一校验这四处（带 tag 时再额外比对 tag）。
- 参考实机（Intel i7-13700HX / RTX 5060 Laptop 8GB / 15.72GB 内存 / Windows 11）的路径信息只作为示例放在 `examples/local_overrides.example.json`：`model_roots / comfyui_dir / llama_cpp_dir / tools_root`（以及可选的 `local_match` 自定义文件名覆盖、`python_exe` 解释器覆盖）写入 `~/.local-ai-hub/local_overrides.json`（控制台「本机扫描」页可直接保存并热重扫），工具链占位符也可通过 `LAH_TOOLS_ROOT` / `LLAMA_CPP_DIR` / `COMFYUI_DIR` 环境变量覆盖（环境变量优先）。
- Qwen4 的实测调优参数（ncmoe=38、128K ctx、端口 8081）来自参考实机启动脚本注释，已写入目录条目的 deploy/description；修改前先核对脚本注释与基准日志，不要凭感觉降配。
- 修改扫描根目录时同步更新 `docs/ARCHITECTURE.md` 与测试夹具，避免文档漂移。

## v0.17.0 专业模式统一与界面动效系统

- **文案统一**：用户可见的旧模式称谓全部替换为「专业模式」（`src` / 文档 / 安装器 / `00_协作`）；内部设置与测试键仍为 `complex`，`MainWindow._mode`、`SettingsService.set_mode("complex")` 与旧 `settings.json` 完全兼容。`tests/test_v017_motion_mode.py` 扫描 `src` 与 README / CHANGELOG / USER_GUIDE / DEVELOPMENT / DESKTOP 及桌面页面文本，禁止再出现旧模式称谓。
- **动效核心（`desktop/motion.py`）**：全局状态 `_ENABLED / _SIMPLE / _REDUCED_OVERRIDE / _OS_REDUCED_CACHE`；`configure(enabled, simple)`、`configure_from_lifecycle(lifecycle)`、`set_reduced_motion(value|None)`、`reset_system_motion_cache()`、`system_prefers_reduced_motion()`（override > `LAH_REDUCE_MOTION`（1/true/yes/on 与 0/false/no/off）> Windows `SystemParametersInfoW(0x1042, SPI_GETCLIENTAREAANIMATION)`，其他平台默认 False）；`enabled()`、`active()`、`is_simple()`、`duration(ms, simple=None)`（关闭或减少动画返回 0，简单模式 ×0.65）。
- **动效 API**：`fade_in_slide(widget, dy=8, ms=180, effect=True)`；`dialog_enter(dialog)`（`windowOpacity` + `geometry` 缩 2.5%）；`animate_menu(menu)`；`pulse_button(button)`（跳过禁用、已有 effect 或正在进行中的按钮）；`animate_toast_in(widget, target, dy=14)` / `animate_toast_out(widget, target, on_done, dy=10)`；`reveal_widget(widget, expanded, ms=170)`（`maximumHeight` 动画，展开结束复位 `16777215`，收起结束隐藏并复位）；`_clear_effect` 仅在当前 effect 匹配时移除并 `deleteLater()`。
- **生命周期与性能注意事项**：动画对象以 Python 属性挂在目标 widget 上（`_motion_enter_anim / _motion_slide_anim / _motion_dialog_anim / _motion_dialog_geo / _motion_menu_anim / _motion_press_anim / _motion_toast_anim / _motion_reveal_anim`），由 widget 作为 Qt 父对象持有；**不要**使用 `QAbstractAnimation.DeleteWhenStopped` 或把动画存进 `setProperty`（会造成 PySide 包装对象悬空 / 清理崩溃）。结束回调负责清空属性并复位首帧透明度 / 几何 / 最大高度；`MotionController(QObject)` 安装在 `QCoreApplication` 上，对 Show 事件的 `QDialog` / `QMenu`、MouseButtonPress 的 `QAbstractButton` 触发对应动效，所有异常在 `eventFilter` 内吞掉。
- **设置**：`settings_service.DEFAULT_SETTINGS["ui"]["animations"] = True`；`describe()["ui"]` 为 `{"theme", "animations"}`；`_validate_values` 要求 bool，否则 `SettingsError("ui.animations must be boolean")`。`MainWindow._animations_setting()` 读取（异常默认 True）；`_apply_motion_preferences()` 调 `motion.configure(enabled, simple=self._mode == "simple")`；`set_animations_setting(enabled, persist=True)` 持久化 `{"ui": {"animations": ...}}` 并即时生效；`navigate()` 调 `fade_in_slide(page, dy=8, ms=180, simple=...)`；`settings_changed` 与 `_apply_mode_ui` 重新应用；Toast 定时结束走 `animate_toast_out`。设置页与简单设置页开关各自 `_sync_animations_switch` / `_animations_enabled` 同步。
- **控件（`desktop/widgets.py`）**：`ProgressBar` 增加 60ms `_flow_timer`，仅当 `active`、可见且为 `(0,0)` 忙碌或 `0 < value < max` 时运行，隐藏 / 完成 / 减少动画即停；`paintEvent` 在 chunk 上叠加移动白色高光带；新增 `BreathingDot(size=10)`（70ms alpha 呼吸，减少动画静态 180）与 `ShimmerLabel(QLabel)`（70ms 沿文字路径移动 accent 渐变，仅 active 时运行）；`__all__` 导出两者；`sync.py` / `onboarding.py` 改用主题感知的 `widgets.ProgressBar`。
- **接入点**：`workbench.py` 流式气泡保存 `_pending_body / _pending_status`，`_refresh_stream_bubble()` 原地更新 `buffer + "▍"` 与「正在思考… / 正在生成…」（专业模式 `ShimmerLabel`，简单模式 `BreathingDot` + 小字；空态呼吸点），异常时回退 `_render_chat_messages()`；`community.py::_render` 前 6 张卡片 `fade_in_slide(card, dy=4, ms=140)`；`dialogs.py::DeploymentDetailDialog` 用 `log_holder` + `_toggle_logs` 调 `reveal_widget` 并切换「收起日志 / 展开日志」；`main_window.py` 负责动效全局安装与开关；`MotionController` 覆盖其余对话框 / 菜单 / 按钮。
- **回归测试**：`tests/test_v017_motion_mode.py`（12 项）覆盖文案扫描、内部键兼容、简单设置专业模式文案、`duration` 与减少动画降级、`ui.animations` 默认 / 校验 / 持久化、窗口开关持久化与即时应用、`fade_in_slide` / `reveal_widget` 清理、弹窗 / 按钮 / Toast / 进度条、`BreathingDot` / `ShimmerLabel`、工作台原地流式与扫光、页面导航与窗口 Toast。
## v0.16.0 社区动态 / 发现最新


- **定位与边界**：纯本地只读 AI 社区资讯聚合；不登录、不发帖 / 评论 / 私信、不引入云依赖、不采集任何用户隐私。为未来云端同步预留 `CommunityService.export_index()`：只输出 `version / exported_at / updated_at / sources / items`，不含代理、本地路径或用户信息。
- **服务与解析**：`lifecycle/services/community.py` 定义 `BUILTIN_SOURCES` 与解析器 `parse_hf_models / parse_github_repos / parse_reddit / parse_hn / parse_civitai / parse_rss_atom`（stdlib `ElementTree`，HTML 清理、`http(s)` 安全 URL、缩略图提取）；`is_civitai_model_safe` 严格 NSFW 过滤（显式 `nsfw=false`、模型 / 版本 / 图片 `nsfwLevel` 均 0–2、无 NSFW 标签，任一不安全即剔除整条，缩略图仅取安全图）。GitHub 最新源 `created:%3E{since}` 的 `{since}` 在抓取时解析为 30 天前日期。
- **预设源（按实测可用性增删）**：默认启用 5 个——`hf_trending`（Hugging Face `sort=trendingScore` API）、`github_trending`（`topic:llm stars:>50`）、`github_latest`（`topic:llm created:>30d`）、`hn_ai`（Algolia `search_by_date`）、`qbitai`（量子位 RSS）。默认关闭可选 2 个——`reddit_localllama`（实测 HTTP 403 限流）、`civitai_safe`（实测直连超时；仅安全内容）；两者保留实现与测试，可一键启用并在设置配置代理后重试。机器之心 `/rss` 实测返回 HTML 数据页而非 RSS，已弃用。
- **抓取、缓存与降级**：每源独立 `httpx.Client(timeout=..., proxy=..., trust_env=False, follow_redirects=True)`；`_http_get` 2 次尝试重试（408/425/429/5xx，backoff 0.25s）；`ThreadPoolExecutor(max_workers=min(8, n))` 并发；单源异常隔离。代理优先 `community.proxy`，否则沿用 `network.proxy`。`LAH_DISABLE_NETWORK=1` 时不发请求、继续返回本地缓存。缓存文件 `<data_dir>/community_cache.json`，按源保存 `items / ok / error / fetched_at / checked_at / stale / attempts / duration_ms`；TTL 检查 `checked_at`；刷新失败保留上次成功条目并标 stale；原子写 `.tmp` 后 replace；可清空。
- **查询行为**：`get_feed(source="all", query="", sort="latest", refresh=False, limit=120)`；`latest` 按时间与热度降序；`today` / `week` 按本地当天起点 / 最近 7 天过滤后按热度排序；`query` 对标题、摘要、来源名、标签、作者做全词子串匹配；返回 `items / total / returned / sources / active_source_ids / source_filter / query / sort / last_updated / last_checked_at / needs_refresh / cache / offline / refreshed`。
- **来源管理**：`add_custom_source / toggle_source / remove_source / restore_defaults / export_sources / import_sources`（JSON 与 OPML 导入、JSON / OPML 导出）；恢复默认保留自定义源并重置内置源启停。设置持久化 `community.custom_sources / source_overrides / removed_sources`。
- **设置与校验（`settings_service`）**：`community.timeout_seconds`（3–60，默认 10）、`cache_ttl_minutes`（1–1440，默认 30）、`max_items_per_source`（5–80，默认 30）、`proxy`（可选）、自定义源（≤50，`http/https` URL）与内置源覆盖 / 移除；保存时非法值抛 `SettingsError`。
- **API（`lifecycle/api/routes_community.py`，已注册 `LIFECYCLE_ROUTERS`）**：`GET /api/community/feed`、`POST /api/community/refresh`、`GET|POST /api/community/sources`、`POST /api/community/sources/restore-defaults`、`GET /api/community/sources/export`、`POST /api/community/sources/import`、`POST /api/community/sources/{id}/toggle`、`DELETE /api/community/sources/{id}`、`GET|POST /api/community/settings`、`POST /api/community/cache/clear`；`CommunityError` / `SettingsError` 统一映射 400。
- **容器与桌面**：`AppContainer.community = CommunityService(self)`；`desktop/pages/community.py` 提供 `CommunityPage`（刷新 / 管理来源 / 清空缓存、上次更新时间与失败来源明细、防抖搜索、最新 / 今日 / 本周、来源 chips、条目卡安全占位与异步缩略图、打开原文 / 复制链接、加载更多）、`SimpleCommunityCard`（简单模式首页与工作台「社区新鲜事」精简卡片，3 条 + 刷新 + 复制 + 查看全部）、`SourceManagerDialog`（启停 / 删除 / 添加自定义 RSS/Atom / 恢复默认 / JSON 与 OPML 导入导出）与 `CommunityThumbnail`（仅 `http(s)` 图片）；`main_window.py` 将 `community` 加入 `NAV_GROUPS / PAGE_MODULES / LEGACY_PAGE_KEYS / PAGE_META`（专业模式 10 组、简单模式仍 6 项）；`widgets.py` 新增 rss / community / news 图标；`settings.py` 社区设置卡（超时 / TTL / 每源条数 / 代理 / 保存 / 管理来源 / 清空缓存），`simple.py` 首页 `SimpleCommunityCard` 与设置页社区卡。
- **回归测试**：`tests/test_v016_community.py`（15 项）覆盖各解析器、RSS/Atom、安全 URL 与 HTML 清理、Civitai NSFW 过滤、刷新 + 缓存 + 筛选 + 搜索 + 今日 / 本周排序 + `export_index`、单源失败隔离 / 重试 / stale、离线缓存与清空、自定义源 CRUD / 恢复默认 / JSON 与 OPML 导入导出 / 抓取、启用 Civitai 的安全过滤、设置校验、API 路由、`CommunityPage` 筛选 / 搜索 / 打开 / 复制、简单卡片与导航入口、`SourceManagerDialog`、设置页社区卡。`tests/test_v0140_dual_mode_ui.py` 同步专业模式 10 组导航断言。

## v0.15.2 浅色极简图标

- **候选与选型**：`scripts/generate_app_icon.py` 提供 3 个浅色极简候选——`a` Soft Node / 中心节点、`b` Soft Petal / 简约花瓣、`c` Abstract H / 抽象 H；内评选定 `a`（白色→淡蓝圆角底 + 柔和蓝 / 青 / 淡紫三个圆点，16px 下仍清晰，无深色块 / 霓虹色 / 文字）。`--variant a --install` 输出 9 帧 `assets/app.ico`（16/20/24/32/40/48/64/128/256）、512px `assets/app.png`、`docs/design/app-icon-{a,b,c}{,-64}.png`、`app-icon-preview.png`、`app-icon-sizes.png`、`app-icon.png` 与 `docs/assets/app-icon.png`。
- **侧栏品牌标**：`desktop/widgets.py::BrandMark` 以 1024 归一化坐标重绘同一浅色中心节点；颜色全部走 `theme.py` 新增的 `brand_*` 令牌（DARK / LIGHT 同值），保持 `test_theme.py` 无硬编码颜色扫描通过。
- **全链路**：PyInstaller `LocalAIHub.spec` 使用 `assets/app.ico`；`installer/LocalAIHub.iss` 的 `SetupIconFile` 与快捷方式图标走新 exe 图标；`desktop_app.py` / `main_window.py` / `tray.py` 读取同一 `app.ico`；`scripts/release_security.py` 关键清单包含 `local_ai_hub/assets/app.ico`，重建后刷新清单并重新签名。
- **回归测试**：`tests/test_v0152_icon.py`（4 项：9 帧解码与尺寸/浅色/圆角透明、512px PNG 与预览、全链路引用、BrandMark 浅色绘制与令牌一致性）。

## v0.15.1 简单模式模型可见性修复

- **数据源未变**：简单工作台与专业模式共用 `WorkbenchService.list_models()`（返回所有已扫描 / 已托管模型及 `supported` / `reason` / `workbench_type`）；v0.15.0 的问题在 UI 层把列表过滤成 `supported == True`，与扫描、完整性校验、缓存或数据目录迁移无关。
- **简单模式分类**：`desktop/pages/simple.py` 的 `simple_model_kind` 将 `component / upscale` 归为 `other`，聊天 / 画图 / 视频 / 3D / 语音保留各自类型；`simple_model_advice` 把未就绪原因转成不含术语的下一步说明；`SimpleHomePage` 同时记录 `_available`（已就绪）与 `_has_installed`（已安装）。
- **工作台选择与切换**：`WorkbenchPage._pick_simple_model` 优先可用 / 已托管模型，没有可用模型时仍返回对应任务的已安装模型；`_resolve_simple_model` 优先尊重已保存选择（即使未就绪）；`_simple_picker_models` 输出「当前任务适配 + 其他已安装模型」全量列表，`_choose_simple_model` 对聊天 / 画图模型持久化到 `workbench_choice.json` 并切换视图，对其他类型显示详情卡（`_simple_detail_card`）。
- **回归测试**：`tests/test_v0151_simple_models.py`（9 项）覆盖简单模式展示 / 切换全部模型、更换弹窗全量列表、未就绪提示、专业模式选择器不变、service 数据源、首页与模型下载页文案。

## v0.15.0 体验增强结构与扩展点

- **新增页面 / 导航**：`desktop/pages/works.py::WorksPage`（简单模式 + 专业模式「我的作品」组）与 `desktop/pages/access_overview.py::AccessOverviewPage`（专业模式「智能管控」首位）；`NAV_GROUPS` 改为 10 组（总览 → 工作台 → AI 漫剧 → 我的作品 → 社区动态 → 模型中心 → 部署与资产 → 方案与性能 → 智能管控[接入总览 → 智能管家 → 外部工具 → MCP → 技能] → 系统设置），`SIMPLE_NAV_GROUPS` 改为 6 项（首页 / 工作台 / 我的作品 / 模型下载 / AI 漫剧 / 设置）。
- **新增服务 / 路由**：`lifecycle/services/works.py::WorksService`（`list_works / delete_work / delete_works / export_index`，稳定 ID 前缀 `image: / file: / chat: / drama:`）、`storage.py::StorageService`（`usage(force=False)` 30s 缓存、`clean(keys, dry_run=False)` 白名单 `logs / updates / temps`）、`lifecycle/api/routes_works.py`（`GET /api/works`、`POST /api/works/delete`）、`routes_storage.py`（`GET /api/storage/usage`、`POST /api/storage/clean`）；`DiagnosticsService.export_bundle_zip(path)`（脱敏报告 + 系统摘要 + 日志尾部 zip，`GET /api/diagnostics/bundle`）与 `migrate_data_dir(target)`（复制 + 校验关键文件 + `migration-pointer.json`；打包运行时写 `HKCU\Software\LocalAIHub\DataDir` 使重启自动生效；源码/环境变量/非 Windows 返回 `switch_applied=False`）。
- **备份扩展**：`BackupService.export_bundle(redact=True, include_drama=True, include_works=True)` 新增 `drama_projects` 与 `works_index` 段；`export_to_file(...)` 成功后经 `settings.update` 记录 `backup.last_backup_at`；导入已有漫剧项目保守跳过。
- **设置扩展（`settings_service.DEFAULT_SETTINGS` + `_validate_values`）**：`security.api_token`（`validate_api_token`；`http_security.resolve_token(cli_token, env_var, settings)` 优先级 CLI > 环境变量 > 设置，`api.create_app` / `lifecycle.main.create_app` / `lifecycle.cli` 均已传入 settings）、`network.proxy`（`validate_proxy_url`，`_apply_proxy_env` 镜像到 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY` 及小写变量）、`system.autostart`（`desktop/autostart.py` 写 `HKCU\...\Run\LocalAIHub` 为 `LocalAIHub.exe --minimized`，`installer\LocalAIHub.iss` 卸载清理）、`ui.complex_notice_shown` / `ui.crash_notice_shown`（首次简→复确认、崩溃一次性提示）、`backup.last_backup_at`；`online.app_update.auto_check / channel / skipped_version` 在 `online_update.py`。
- **工作台流式与取消**：`WorkbenchService.chat_stream(record, payload, cancel_event)` + `WorkbenchCancelled`（取消不写失败历史）；桌面 `workbench.py` 用 `run_task` 后台跑流式、60ms 节流刷新、停止置 `cancel_event`；画图在 system_stats 探测前、提交 `/prompt` 前与轮询每轮检查取消；简单模式模型选择存 `<data_dir>/workbench_choice.json`（`get_simple_choice / save_simple_choice`）。
- **漫剧增强**：`drama/models.py` 新增 `queued` 状态、任务 timings；`providers` 暴露 `missing_capabilities / environment_ready`；`drama/service.py` 提供 `project_storage / project_delete_preview / interrupted_projects / delete_project`；REST `GET /api/drama/projects/{id}/delete-preview`、`GET /api/drama/projects/{id}/interrupted`。
- **简单模式向导**：`onboarding.py` 按 `settings.mode` 分支，简单模式 zero-decision 向导（`text_code / image / drama` → `ob.set_purposes` → deploy / plan / deployment_status）；专业模式保留原 6 步；`simple.py` 设置页退出程序 / 关闭即退出开关（默认仍 `tray.close_to_tray=True`）、导出诊断走 `DiagnosticsService.export_bundle_zip`。
- **云端扩展边界**：见 `docs/CLOUD_READINESS.md`（稳定 ID、ISO-8601 UTC 时间戳、UI 与服务解耦、不硬编码路径、备份 / 导出可复用）。
- **测试**：`tests/test_v015_workbench.py`、`tests/test_v015_drama.py`、`tests/test_v015_update_security.py`、`tests/test_v015_works_storage.py`（13 项，含迁移注册表切换）、`tests/test_v015_simple_onboarding.py`；更新 `test_v0140_dual_mode_ui.py`、`test_desktop.py`、`test_tray_desktop.py`、`test_settings_theme.py`、`test_compat_desktop.py` 等受影响断言。

## v0.14.0 双模式与桌面 UI 结构说明

- 桌面界面按模式分两套页面入口：`desktop/main_window.py` 定义 `NAV_GROUPS`（专业模式 8 组 / 19 页）与 `SIMPLE_NAV_GROUPS`（简单模式 5 项）；`SIMPLE_PAGE_CLASSES` 只在简单模式下把 `dashboard` / `model_plaza` / `settings` 替换为 `desktop/pages/simple.py` 的 `SimpleHomePage` / `SimpleDownloadsPage` / `SimpleSettingsPage`，其余页面（工作台、AI 漫剧）共用同一实现并按 `settings.mode` 切换内部体验。
- 默认首页：`MainWindow.__init__` 同步读取持久化模式后默认 `navigate("workbench")`；模式切换调用 `_rebuild_nav_for_mode()` 重建侧栏与页面缓存并落回工作台。
- 图标：`python scripts/generate_app_icon.py --variant a --install` 生成 9 帧 `src/local_ai_hub/assets/app.ico`、512px `app.png`、`docs/design/app-icon-*.png`（v0.15.2 起为浅色极简三候选与对比 / 尺寸预览）与 `docs/assets/app-icon.png`。
- 回归测试：`tests/test_v0140_dual_mode_ui.py` 覆盖双模式导航/默认落点/焦点 QSS/图标/名称；`tests/test_simple_mode_plaza_workbench.py` 覆盖简单下载页与简单工作台；`tests/test_desktop.py`、`tests/test_theme.py` 保留专业模式与主题测试。
- 构建：`powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1` 后 `powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`，输出 `dist\LocalAIHub-Setup-0.17.0.exe`。

