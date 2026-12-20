# 本机本地 AI 资产说明书（产品向导盘点）

> 采集时间：2026-12-20（Asia/Shanghai）
> 采集方式：**纯只读** —— 仅列文件名、目录与体积，未修改 / 删除 / 启动 / 停止任何进程、模型或服务；未读取大权重文件内容。
> 扫描基线：
> - 生命周期最新一次扫描：`C:\Users\18744\.local-ai-hub\lifecycle\last_scan.json`（`found=16`，2026-12-19 11:55 UTC）
> - 历史深扫缓存：`C:\Users\18744\.local-ai-hub\scan_cache.json`（`count=43`，`total_size_gb=193.5`，未截断、未超时）
> - 项目内置目录词表：`src\local_ai_hub\data\model_catalog.json`（29 条）、`src\local_ai_hub\lifecycle\data\model_catalog.json`（47 条）
>
> 说明：体积以本机文件系统实测为准（GB，保留两位小数）；与扫描 JSON 中记录的体积存在小幅差异，属统计口径不同所致。

---

## 1. 硬件与运行时总览

### 1.1 硬件

| 项 | 值 | 备注 |
|---|---|---|
| 独立显卡 | NVIDIA GeForce RTX 5060 Laptop GPU | 显存 **8151 MiB（8 GB）**，驱动 616.92 |
| 核显 | Intel(R) UHD Graphics | 桌面基线输出 |
| 虚拟显示 | Todesk Virtual Display Adapter | 远程桌面虚拟显示器，不占显存 |
| 内存 | 15.7 GB（物理 16 GB） | 大模型需磁盘流式 + 页面文件兜底 |
| 磁盘 C: | 空闲 75.9 GB / 总 298.9 GB | 系统盘 |
| 磁盘 D: | 空闲 22.8 GB / 总 652.9 GB | 模型与工具主盘（空间最紧张） |
| 磁盘 E: | 空闲 111.5 GB / 总 953.6 GB | NVMe（三星 PM9A1），GGUF 文本模型所在 |
| 磁盘 F: | 空闲 241.5 GB / 总 953.9 GB | 备用模型盘（当前为空目录） |

### 1.2 运行时与工具链

| 组件 | 是否存在 | 版本 / 路径 / 端口 | 说明 |
|---|---|---|---|
| ComfyUI | ✅ | **v0.46.0**（git `a277b5b`）；`D:\ComfyUI\ComfyUI_windows_portable\ComfyUI`；端口 **8188** | 启动脚本 `D:\ComfyUI\start_8188.bat`：`--windows-standalone-build --port 8188 --cache-none --reserve-vram 0 --use-sage-attention`；当前 8188 正在监听（PID 12980，embedded Python） |
| ComfyUI 内置 Python | ✅ | Python **3.13.14**；`python_embeded\python.exe` | 随便携包捆绑 |
| llama.cpp | ✅ | `D:\llm\llama-win`（cuBLAS 13 绑定，约 809 MB）；`llama-server.exe` 等 26 个 CLI | 启动脚本 `D:\llm\start-llama-server.ps1`：端口 **8081**，别名 `qwen4-35b`，上下文 131072，`-ncmoe 38`，`--reasoning-budget 0`；当前 **未监听** |
| 独立 Python | ✅ | Python **3.12.10**；`D:\AItools\python312\python.exe` | 另有 `env-cosyvoice3` venv（3.12.10）、`IndexTTS\.venv`（3.11.16）、`blender-mcp\.venv`（3.11） |
| Node / npm | ✅ | Node **v22.23.2** / npm **10.9.8**（Doubao 沙箱运行时捆绑）；`D:\AItools\node-global` 内置 playwright-cli | 全局 node_modules 244 项 |
| Blender | ✅ | **5.3.0**（build 2026-11-10）；`D:\AItools\Blender\blender.exe`；GUI 运行中，addon socket **9876** | 便携模式，配置/插件留在 `D:\AItools\Blender\portable`；未写注册表、未装系统服务 |
| blender-mcp | ✅ | mcp-for-blender **2.4.1** + mcp-proxy **0.15.2**；HTTP 桥 **8765**；代码 `D:\AItools\mcp\blender-mcp` | stdio 服务器经 9876 连 Blender；注册表 Run + 计划任务 `BlenderMCP-Watchdog` 每 5 分钟自愈；当前 8765 / 9876 均在监听 |
| ffmpeg / ffprobe | ✅ | ffmpeg **9.0**（Gyan full_build）；winget 安装目录 | 视频转码/拼接/抽帧工具链 |
| Git | ✅ | **2.53.0.windows.2**；`D:\git\Git\cmd\git.exe` | — |
| CUDA Toolkit | ❌ | 无独立 `nvcc` | 依赖便携包内置 torch 与 cuBLAS 13 DLL（`llama-win\cublas64_13.dll` 等） |
| Ollama | ❌ | 未安装（无 PATH、无安装目录、11434 未监听） | `D:\llm` 留有旧 `Modelfile.ollama`、`run_ollama.sh` 等残骸；当前文本模型走 llama.cpp |

### 1.3 正在监听的本地服务（盘点时点）

| 端口 | 进程 | 用途 |
|---|---|---|
| 8188 | ComfyUI embedded Python（PID 12980） | 图像 / 视频 / 3D 生成工作流 |
| 9876 | Blender（PID 38568） | MCP addon socket |
| 8765 | Python 3.11（PID 39300，blender-mcp .venv） | stdio→HTTP MCP 桥 |
| 8081 | — | llama-server（当前未启动） |
| 11434 | — | Ollama（未安装） |

---

## 2. 已装模型清单

> 列说明：**类别** 取值 = 文本 / 图像 / 视频 / 超分 / 语音TTS / 语音识别ASR / 3D / LoRA / VAE·编码器。
> **last_scan** = 能否在 `last_scan.json`（生命周期最新一次）命中；`cache✅` 表示仅在 `scan_cache.json` 历史深扫中出现。

### 2.1 ComfyUI 生态（`D:\ComfyUI\ComfyUI_windows_portable\ComfyUI\models`，合计约 123.51 GB，38 个权重文件）

| # | 名称（文件） | 类别 | 体积 GB | 子目录 | 一句话作用 | 归属生态 | last_scan |
|---|---|---|---|---|---|---|---|
| 1 | hunyuan_3d_v2.1.safetensors | 3D | 6.86 | checkpoints | 混元 3D 2.1 图生 3D 整备大模型（DiT + 解码器合一） | ComfyUI | ✅ |
| 2 | dino_v3_vit_l.safetensors | VAE·编码器 | 1.13 | clip_vision | DINOv3 ViT-L 图像条件 CLIP-Vision 编码器（供 H3 / TRELLIS2 取条件） | ComfyUI | ❌（cache✅） |
| 3 | minimax_h3_ref2va_pruned_int8_convrot.safetensors | 视频 | 19.53 | diffusion_models | MiniMax H3 Ref2VA 33B 参考生视频 + 原生音频主干（INT8 ConvRot） | ComfyUI | ✅ |
| 4 | qwen_image_2.1_int8_convrot.safetensors | 图像 | 6.76 | diffusion_models | Qwen-Image 2.1 文生图 / 图生图主干（INT8 ConvRot） | ComfyUI | ✅ |
| 5 | qwen-image-edit-2511-Q4_K_M.gguf | 图像 | 11.96 | diffusion_models | Qwen-Image-Edit 2511 图像编辑主干（GGUF Q4_K_M，经 GGUF 节点加载） | ComfyUI (GGUF) | ❌（cache✅） |
| 6 | relayvsr_x2_lightx2v_int8_convrot.safetensors | 超分 | 4.81 | diffusion_models | RelayVSR ×2 LightX2V 视频超分（INT8 ConvRot） | ComfyUI | ✅ |
| 7 | seedvr2_7b_int8_convrot.safetensors | 超分 | 7.76 | diffusion_models | SeedVR2 7B 视频超分（本机默认超分方案，INT8 ConvRot） | ComfyUI | ✅ |
| 8 | trellis_2_int8_convrot.safetensors | 3D | 4.89 | diffusion_models | TRELLIS 2 图生 3D 主干（INT8 ConvRot） | ComfyUI | ✅ |
| 9 | rife47.pth | 超分（插帧） | 0.02 | frame_interpolation | RIFE 4.7 视频补帧 / 插帧 | ComfyUI | ❌（cache✅） |
| 10 | minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors | LoRA | 1.82 | loras | H3 图生视频 8 步 Turbo 加速 LoRA | ComfyUI | ❌（cache✅） |
| 11 | minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors | LoRA | 1.82 | loras | H3 参考生视频 4 步 Turbo 加速 LoRA | ComfyUI | ❌（cache✅） |
| 12 | minimax_h3_turbo_v4_step600_ema.safetensors | LoRA | 0.73 | loras | H3 Turbo v4 step600 EMA 蒸馏 LoRA | ComfyUI | ❌（cache✅） |
| 13 | pika_h3_flex_ref2va_comfy_bf16.safetensors | LoRA | 1.82 | loras | Pika H3 Flex 参考生视频 LoRA | ComfyUI | ❌（cache✅） |
| 14 | qwen-image-2.1-consistency.safetensors | LoRA | 0.15 | loras | Qwen-Image 2.1 角色/画面一致性 LoRA | ComfyUI | ❌（cache✅） |
| 15 | Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors | LoRA | 0.79 | loras | Qwen-Edit 2511 Lightning 4 步加速 LoRA | ComfyUI | ❌（cache✅） |
| 16 | qwen-image-edit-2511-multiple-angles-lora.safetensors | LoRA | 0.27 | loras | Qwen-Edit 2511 多角度生成 LoRA | ComfyUI | ❌（cache✅） |
| 17 | qwen_2.5_vl_7b_fp8_scaled.safetensors | VAE·编码器 | 8.74 | text_encoders | Qwen2.5-VL 7B 文本 / 视觉编码器（FP8） | ComfyUI | ❌（cache✅） |
| 18 | qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors | VAE·编码器 | 8.82 | text_encoders | Qwen3.5 9B 图像 i2i 位置编码编码器（INT8） | ComfyUI | ❌（cache✅） |
| 19 | qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors | VAE·编码器 | 14.61 | text_encoders | Qwen3-VL 32B H3 文本 / 视觉编码器（NVFP4 AWQ） | ComfyUI | ❌（cache✅） |
| 20 | qwen3vl_8b_int8_convrot.safetensors | VAE·编码器 | 8.71 | text_encoders | Qwen3-VL 8B 文本 / 视觉编码器（INT8） | ComfyUI | ❌（cache✅） |
| 21 | 4x-UltraSharp.pth | 超分 | 0.06 | upscale_models | 通用图像 ×4 锐化超分 ESRGAN 权重 | ComfyUI | ❌（cache✅） |
| 22 | RealESRGAN_x4plus.pth | 超分 | 0.06 | upscale_models | RealESRGAN x4plus 图像 ×4 超分 | ComfyUI | ❌（cache✅） |
| 23 | minimax_h3_audio_vae_fp32.safetensors | VAE·编码器 | 0.56 | vae | H3 音频 VAE（FP32） | ComfyUI | ❌（cache✅） |
| 24 | minimax_h3_video_vae_fp16.safetensors | VAE·编码器 | 4.85 | vae | H3 视频 VAE（FP16） | ComfyUI | ❌（cache✅） |
| 25 | minimax_h3_video_vae_int8_convrot.safetensors | VAE·编码器 | 2.62 | vae | H3 视频 VAE（INT8） | ComfyUI | ❌（cache✅） |
| 26 | qwen_image_2.1_vae_bf16.safetensors | VAE·编码器 | 0.63 | vae | Qwen-Image 2.1 VAE（BF16） | ComfyUI | ❌（cache✅） |
| 27 | qwen_image_vae.safetensors | VAE·编码器 | 0.24 | vae | Qwen-Image VAE | ComfyUI | ❌（cache✅） |
| 28 | relayvsr_flash_vae_x2_fp32.safetensors | VAE·编码器 | 0.12 | vae | RelayVSR Flash ×2 VAE（FP32） | ComfyUI | ❌（cache✅） |
| 29 | seedvr2_ema_vae_fp16.safetensors | VAE·编码器 | 0.47 | vae | SeedVR2 EMA VAE（FP16） | ComfyUI | ❌（cache✅） |
| 30 | trellis_2_shape_vae_bf16.safetensors | VAE·编码器 | 1.02 | vae | TRELLIS2 形状 VAE（BF16） | ComfyUI | ❌（cache✅） |
| 31 | trellis_2_texture_vae_bf16.safetensors | VAE·编码器 | 0.88 | vae | TRELLIS2 纹理 VAE（BF16） | ComfyUI | ❌（cache✅） |
| 32 | taef1 / taesd / taesdxl 近似编解码器（encoder + decoder 共 6 个） | VAE·编码器 | ≈0.012 | vae_approx | 预览 / 低分辨率快速编解码的近似 VAE（TAESD/TAEF1） | ComfyUI | ❌（cache❌） |

### 2.2 语音 TTS 生态（`D:\AItools\models`）

| # | 名称 | 类别 | 体积 GB | 路径 | 一句话作用 | 归属生态 | last_scan |
|---|---|---|---|---|---|---|---|
| 33 | IndexTTS-2.5 整套 | 语音TTS | 10.22 | `D:\AItools\models\IndexTTS-2.5` | IndexTTS 2.5 多语种语音合成（情绪控制 / 音色克隆，中英日韩粤） | IndexTTS | ✅ |
| 33a | └ gpt.pth / codec.pth / s2mel.pth / feat1.pt / feat2.pt / wav2vec2bert_stats.pt | 语音TTS（组件） | 3.04 / 0.57 / 0.39 / 小 | 同上 | IndexTTS 语言模型、声码器、声学特征统计等内部组件 | IndexTTS | ❌（仅目录级命中） |
| 33b | └ qwen0.6bemo4-merge（model.safetensors 1.11 GB） | VAE·编码器 | 1.13 | 同上 `qwen0.6bemo4-merge` | Qwen 0.6B 语音情感 / 情绪条件编码器 | IndexTTS | ✅（单列命中） |
| 33c | └ hf_cache\w2v-bert-2.0（4.33 GB） | 语音识别ASR / 编码器 | 4.33 | 同上 `hf_cache\w2v-bert-2.0` | w2v-BERT 2.0 语音表征编码器（TTS 前端条件） | IndexTTS | ✅（单列命中） |
| 33d | └ hf_cache\bigvgan（0.42 GB） | VAE·编码器（声码器） | 0.42 | 同上 `hf_cache\bigvgan` | BigVGAN 神经声码器（特征波形重建） | IndexTTS | ❌（cache❌） |
| 33e | └ hf_cache\semantic_codec（0.17 GB） | VAE·编码器（语义编解码） | 0.17 | 同上 `hf_cache\semantic_codec` | 语义码本 / 语音语义编解码器 | IndexTTS | ❌（cache❌） |
| 34 | CosyVoice3-0.5B-2512 整套 | 语音TTS | 5.05 | `D:\AItools\models\CosyVoice3-0.5B-2512` | CosyVoice 3 0.5B 语音合成（流式 / 音色复刻） | CosyVoice | ✅（仅 BlankEN 子项命中） |
| 34a | └ llm.pt 1.89 / flow.pt 1.24 / hift.pt 0.08 / speech_tokenizer_v3.onnx 0.90 / campplus.onnx 0.03 / CosyVoice-BlankEN 0.92 | 语音TTS（组件） | 5.05 | 同上 | LLM 语音模型、流匹配、HiFi 声码器、语音令牌化、说话人嵌入、空白英文说话人参考 | CosyVoice | 部分 ✅ |

### 2.3 语音识别 ASR 生态

| # | 名称 | 类别 | 体积 GB | 路径 | 一句话作用 | 归属生态 | last_scan |
|---|---|---|---|---|---|---|---|
| 35 | models--Systran--faster-whisper-medium | 语音识别ASR | 1.43 | `D:\hf_models` | faster-whisper medium 中英转写（主用 ASR） | faster-whisper | ✅ |
| 36 | models--Systran--faster-whisper-small | 语音识别ASR | 0.90 | `D:\asr_models` | faster-whisper small HF 缓存（与 #37 重复副本） | faster-whisper | ✅ |
| 37 | small（展开目录） | 语音识别ASR | 0.45 | `D:\asr_models\small` | faster-whisper small 展开权重（model.bin 461 MB，与 #36 重复） | faster-whisper | ✅ |
| 38 | tiny | 语音识别ASR | 0.07 | `D:\asr_models\tiny` | faster-whisper tiny 快速 / 低资源转写 | faster-whisper | ✅ |
| 39 | models--facebook--w2v-bert-2.0（空壳） | 语音识别ASR / 编码器 | 0.00 | `D:\hf-cache\hub` | w2v-BERT 2.0 缓存壳（仅 `refs/main`，无快照权重；实际权重见 #33c） | HuggingFace | ✅（空壳） |

### 2.4 文本大模型生态（llama.cpp / GGUF）

| # | 名称 | 类别 | 体积 GB | 路径 | 一句话作用 | 归属生态 | last_scan |
|---|---|---|---|---|---|---|---|
| 40 | Qwen4-35B-A3B-Uncensored-AD-IQ3_S | 文本 | 29.79 | `E:\llm\models\Qwen4-35B-A3B-Uncensored-AD-IQ3_S` | Qwen4 35B-A3B MoE 去审查版 GGUF IQ3_S；`00001` 18.22 GB + `00002` 10.73 GB + `mmproj-Qwen4-35B-A3B-F16.gguf` 0.84 GB（多模态投影） | llama.cpp | ✅ |

### 2.5 Hunyuan3D 便携版（`D:\AItools\HY3D2\Hunyuan3D2_WinPortable`）

| # | 名称 | 类别 | 体积 GB | 路径 | 一句话作用 | 归属生态 | last_scan |
|---|---|---|---|---|---|---|---|
| 41 | models--tencent--Hunyuan3D-2.1 | 3D | 13.88 | `HuggingFaceHub\models--tencent--Hunyuan3D-2.1` | 混元 3D 2.1 完整管线：DiT v2-1 + PaintPBR v2-1（图像编码器/文本编码器/UNet/VAE）+ VAE v2-1 | Hunyuan3D | ❌（cache✅） |
| 42 | facebook\dinov2-giant | VAE·编码器 | 4.23 | `HuggingFaceHub\facebook\dinov2-giant` | DINOv2 Giant 图像特征编码器（混元 3D 条件提取） | Hunyuan3D | ❌（cache✅） |
| 43 | models--facebook--dinov2-giant | VAE·编码器 | 4.23 | `HuggingFaceHub\models--facebook--dinov2-giant` | 同上 HF 缓存副本（与 #42 重复） | Hunyuan3D | ❌（cache✅） |
| 44 | extras\u2net.onnx | VAE·编码器（抠图） | 0.16 | `extras` | U2Net 背景移除 / 前景抠图模型 | Hunyuan3D | ❌（cache✅） |
| 45 | ckpt\RealESRGAN_x4plus.pth | 超分 | 0.06 | `Hunyuan3D-2.1\hy3dpaint\ckpt` | 混元 3D 内置图像 ×4 超分（与 #22 重复） | Hunyuan3D | ❌（cache✅） |

### 2.6 空 / 占位根目录

| 路径 | 状态 |
|---|---|
| `D:\models` | 空目录，无模型文件 |
| `D:\llm\models` | 空目录，无模型文件（GGUF 文本模型实际在 `E:\llm\models`） |
| `F:\llm-models` | 空目录，无模型文件 |
| `D:\hf-cache\hub\models--facebook--w2v-bert-2.0` | 仅 `refs/main` 占位，无快照与 blob（0 GB 空壳） |
| ComfyUI 各 `put_xxx_here` 占位文件 | 目录内提示占位文本，非权重 |

### 2.7 资产数量与体积汇总

| 类别 | 条目数 | 实测体积合计 GB |
|---|---|---|
| 文本 | 1 | 29.79 |
| 图像 | 2 | 18.72 |
| 视频 | 1 | 19.53 |
| 超分（含插帧、图像超分） | 6 | 12.77 |
| 语音TTS（整套） | 2 | 15.27 |
| 语音识别ASR | 4 套（含 1 重复；去重后 1.95） | 2.85 |
| 3D | 3 | 25.63 |
| LoRA | 7 | 7.40 |
| VAE·编码器（含 TTS/ASR/3D 辅助编码器；与上行交叉，不重复计入合计） | 20+ 项 | ≈65.4 |
| **模型权重占用合计（含重复副本与旧快照）** | **约 50 项（含组件子项）** | **≈199.9** |

> 分组实测体积：ComfyUI models 123.51 GB、AItools\models 15.28 GB、E:\llm\models 29.79 GB、HY3D2 HuggingFaceHub 18.12 GB、asr_models 1.43 GB、hf_models 1.43 GB、HY3D2 extras 0.16 GB；另有 `D:\AItools\IndexTTS\checkpoints` 旧快照副本 10.22 GB（见下）。
>
> 重复 / 冗余提示：① `D:\asr_models` 内 small 与 HF 缓存 small 互为副本；② HY3D2 内 dinov2-giant 两份互为副本；③ HY3D2 内置 RealESRGAN 与 ComfyUI upscale_models 重复；④ `D:\AItools\IndexTTS\checkpoints`（40 文件，10.22 GB）是 `models\IndexTTS-2.5`（47 文件）的一份旧快照副本，路径不在任何扫描根内（见第 6 节）。

---

## 3. 已装工具与自定义节点清单

### 3.1 ComfyUI 自定义节点（`D:\ComfyUI\ComfyUI_windows_portable\ComfyUI\custom_nodes`）

| 节点包 | 版本 / 提交 | 作用 |
|---|---|---|
| **ComfyUI-Manager** | 提交 `983cd37`（注册表更新管理器） | ComfyUI 节点包 / 依赖的安装、更新、禁用与注册表管理；`requirements.txt` 含 GitPython、PyGithub、transformers、huggingface-hub 等 |
| **ComfyUI-GGUF** | 提交 `ff8d486`（支持 Qwen3.5 GGUF 文本编码器） | 在原生 ComfyUI 中加载 GGUF 量化的 DiT/UNet 模型与量化 T5/文本编码器；低显存下用低位宽量化跑图像/视频主干 |
| **ComfyUI-H3-Motion-Context** | 提交 `81f782e` | MiniMax H3 镜头衔接节点：把上一镜头的末帧与音频喂给下一镜头，使运动、速度、方向与音频跨剪辑连续；渲染前对 ComfyUI 实时代码做算术校验 |
| **ComfyUI-Drama3Panel** | 提交 `310c26d`（多图载入 + 素材库） | 短剧覆盖式项目面板：剧本 / 提示词 / 资产 / 视频一屏管理；配套 AutoDrama V3 Agent 技能，负责设定、审核、查看与手改 |
| **TE_MAN** | v3.8.3（提交 `acec3dc`，新增 MAGI-2 渠道） | 本地 + 在线 API 双线兼容的无限画布插件：一键分镜 / 三视图 / 故事板 / 九宫格、素材与提示词库、构想台 AI、3D 导演台、文本工具节点、节点自动连线、视频图片对比；要求 Python 3.12/3.13 |

### 3.2 推理服务与工作流工具

| 工具 / 工作流 | 位置 | 作用 |
|---|---|---|
| **llama.cpp 服务端** | `D:\llm\llama-win\llama-server.exe` | OpenAI 兼容 `/v1/chat/completions` 文本服务；`start-llama-server.ps1` 幂等拉起、命名互斥锁、`/health` + `/props` 双校验防端口误判；别名 `qwen4-35b`，端口 8081 |
| **TRELLIS2 工作流脚本** | `D:\AItools\TRELLIS2\run_trellis2.py` + `workflow_512.json / 1024.json / 1024raw.json / 1536.json / bust1024.json` | 经 ComfyUI 8188 提交 TRELLIS2 图生 3D 管线：DINOv3 条件 → UNet 主干 → 形状 VAE → 形状阶段 → 上采样 → 纹理阶段；分辨率 512/1024/1024raw/1536/半身像可选，种子、纹理分辨率、抽面数量走环境变量 |
| **IndexTTS 仓库与 venv** | `D:\AItools\IndexTTS`（`.venv` Python 3.11.16，`backends/ indextts/ checkpoints/`） | IndexTTS 2.5 推理代码与本地环境；`checkpoints` 为旧快照副本（见 2.7 / 第 6 节） |
| **CosyVoice 仓库** | `D:\AItools\CosyVoice`（`cosyvoice/ runtime/ webui.py` 等） | CosyVoice 3 推理代码与 WebUI；权重在 `D:\AItools\models\CosyVoice3-0.5B-2512`，仓库内未另存大权重 |
| **HY3D2 便携版** | `D:\AItools\HY3D2\Hunyuan3D2_WinPortable`（`Hunyuan3D-2 / -2-vanilla / -2.1`、`python_standalone`、`WinScripts-GUI / Legacy`） | 混元 3D 2.1 Windows 便携推理：独立 Python 运行时 + GUI / 旧版脚本 + HuggingFaceHub 缓存权重 |
| **Blender 5.3.0 便携版** | `D:\AItools\Blender`（`portable\config`、`portable\scripts\addons\blender_mcp.py`） | 3D 建模 / 材质 / 渲染宿主；MCP addon 启用后在 127.0.0.1:9876 起 socket 服务 |
| **blender-mcp 服务** | `D:\AItools\mcp\blender-mcp`（`.venv` Python 3.11，`blender_cli.py / run_http_proxy.py / start_blender_mcp.ps1 / verify_client.py`） | mcp-for-blender 2.4.1 stdio 服务器 + mcp-proxy 0.15.2 Streamable HTTP 桥（8765，`/mcp`、`/`、`/sse`、`/healthz`）；注册表 Run + 计划任务 Watchdog 自愈；实测 12 个工具，protocol 17 |
| **ffmpeg / ffprobe** | winget Gyan 9.0 full_build | 音视频转码、拼接、抽帧、probe 元信息；漫剧成片合成工具链 |
| **Node 全局环境** | `D:\AItools\node-global\node_modules`（playwright-cli 等 244 项） | 前端 / 浏览器自动化相关 Node 依赖 |
| **技能与暂存源码** | `D:\AItools\skills-src\shuohao-skills`、`staging\ComfyUI-H3-Motion-Context`、`staging\ComfyUI-H3-upgrade-kit`、`_drama3panel_src`、`ref_library\留存原件` | Agent 技能源码、H3 节点升级包暂存与参考素材留存（非运行时模型） |

### 3.3 关键脚本 / 配置留痕（`D:\llm`）

- 启动编排：`start-llama-server.ps1`（主）、`start-claude-qwen4-code.ps1`、`start-dsh-qwen4.ps1`、`start-dsh-with-qwen4.bat`、`start-llama-server.bat`。
- 旧 Ollama 残骸：`Modelfile.ollama`、`run_ollama.sh`、`run-qwen4-ollama.sh`、`ollama-create.*`、`ollama-qwen4.json`（Ollama 本体已不在）。
- 测速 / 诊断：`llama-bench`、`llama-batched-bench`、`bench-win-*.log`、`gpu-win.log`、`diag*.sh` 等。

---

## 4. 这些资产在 AI 漫剧 / 文本 / 编程工作流里的角色

- **文本大模型（Qwen4-35B-A3B GGUF，llama.cpp）**：剧本改写、分镜提示词扩写、台词打磨、代码生成与调试的本地大脑；MoE 架构在 16 GB 内存 + 8 GB 显存下靠磁盘流式跑，长上下文走 131072 窗口。
- **图像生成（Qwen-Image 2.1 / Qwen-Image-Edit 2511）**：漫剧角色立绘、场景概念图、画面重绘与局部编辑；配套一致性 / 多角度 / Lightning 加速 LoRA 保证角色跨镜头统一并压缩出图步数。
- **视频生成（MiniMax H3 Ref2VA）**：参考图生视频 + 原生音频的漫剧镜头主干；H3-Motion-Context 节点负责跨镜头运动与声音衔接，turbo / Pika Flex LoRA 做步数与风格加速。
- **视频 / 图像超分（SeedVR2 7B、RelayVSR ×2、RealESRGAN、4x-UltraSharp、RIFE 4.7）**：成片 960×540 → 1920×1080 的默认超分（SeedVR2 7B INT8），辅以 RelayVSR ×2 与传统 ESRGAN 图像放大；RIFE 负责帧率补足与动作顺滑。
- **语音 TTS（IndexTTS 2.5、CosyVoice3 0.5B）**：角色配音、旁白与情绪台词合成；IndexTTS 偏情绪控制与音色克隆，CosyVoice3 作为流式复刻备选。
- **语音识别 ASR（faster-whisper medium/small/tiny、w2v-bert-2.0）**：台词稿校对、录音转写、字幕生成；medium 主用，small/tiny 做低资源快速转写，w2v-bert 为 TTS 前端提供语音表征条件。
- **3D 生成（TRELLIS 2、Hunyuan3D 2.1、Hunyuan3D v2.1 便携管线）**：单图生成角色 / 道具 3D 网格与纹理，供漫剧镜头转台、道具展示或 Blender 二次精修；DINOv2 Giant 为 3D 管线提供图像特征条件。
- **VAE / 文本·视觉编码器（H3 视频/音频 VAE、Qwen VAE、TRELLIS 形状/纹理 VAE、Qwen2.5-VL / Qwen3-VL / Qwen3.5 编码器、DINOv3 ViT-L、qwen0.6bemo、bigvgan、semantic_codec、u2net）**：不直接出片，而是各主干模型的潜空间编解码、条件编码与抠图前置；缺任意一个，对应工作流都无法加载。
- **工具链（ComfyUI 编排、blender-mcp、ffmpeg、Node/Git/Python 多运行时）**：ComfyUI 承载图像/视频/3D 节点编排；blender-mcp 让 Agent 远程驱动 Blender 建模；ffmpeg 完成成片合流；多版本 Python/Node 环境隔离各套推理依赖。

---

## 5. 机器可读：关键词 → 角色映射建议（JSON）

> 供产品向导识别「这个文件是干什么的」。`keywords` 为文件名 / 目录名可命中的子串（小写匹配）；`category` 与第 2 节口径一致；`runtime` 为归属生态。

```json
{
  "schema_version": "1.0",
  "generated_at": "2026-12-20",
  "roles": [
    {
      "role_id": "text-qwen4-35b-a3b-gguf",
      "role_name": "Qwen4 35B-A3B 文本大模型（GGUF）",
      "category": "text",
      "runtime": "llama.cpp",
      "description": "MoE 35B-A3B 去审查版 GGUF，本地对话/推理/代码生成；多模态投影 mmproj 负责看图。",
      "usage": "剧本与台词打磨、提示词扩写、编程辅助；经 llama-server 8081 提供 OpenAI 兼容接口。",
      "keywords": ["qwen4-35b-a3b", "qwen4-35b", "uncensored-ad-iq3_s", "mmproj-qwen4-35b", "00001-of-00002", "00002-of-00002"]
    },
    {
      "role_id": "image-qwen-image-2.1",
      "role_name": "Qwen-Image 2.1 图像主干",
      "category": "image",
      "runtime": "comfyui",
      "description": "Qwen-Image 2.1 文生图/图生图扩散主干（INT8 ConvRot）。",
      "usage": "漫剧立绘、场景概念图、画面生成；配 Qwen VAE 与一致性 LoRA。",
      "keywords": ["qwen_image_2.1", "qwen-image-2.1", "qwen_image_2.1_int8"]
    },
    {
      "role_id": "image-qwen-image-edit-2511",
      "role_name": "Qwen-Image-Edit 2511 图像编辑主干",
      "category": "image",
      "runtime": "comfyui",
      "description": "Qwen-Image-Edit 2511 局部重绘/图像编辑模型，GGUF Q4_K_M 打包，经 ComfyUI-GGUF 加载。",
      "usage": "角色换装、道具替换、画面局部修改；配 Lightning 4 步与多角度 LoRA。",
      "keywords": ["qwen-image-edit-2511", "qwen-image-edit-2511-q4_k_m", "qwen-image-edit-2511-multiple-angles"]
    },
    {
      "role_id": "video-minimax-h3-ref2va",
      "role_name": "MiniMax H3 Ref2VA 视频主干",
      "category": "video",
      "runtime": "comfyui",
      "description": "MiniMax H3 33B 参考生视频 + 原生音频主干（INT8 ConvRot），配 Qwen3-VL 32B 编码器与视频/音频 VAE。",
      "usage": "漫剧镜头图生视频/参考生视频；用 H3-Motion-Context 做跨镜头衔接，turbo/Pika LoRA 加速。",
      "keywords": ["minimax_h3", "minimax-h3", "h3_ref2va", "ref2va", "h3_ref2v", "fl2v", "h3_fl2v", "h3_turbo", "h3_video_vae", "h3_audio_vae", "pika_h3", "pika-h3-flex"]
    },
    {
      "role_id": "upscale-seedvr2-7b",
      "role_name": "SeedVR2 7B 视频超分",
      "category": "upscale",
      "runtime": "comfyui",
      "description": "SeedVR2 7B 视频超分修复模型（INT8 ConvRot）+ EMA VAE fp16。",
      "usage": "960×540 出片 ×2 升 1920×1080 的默认超分方案；长片段分段处理。",
      "keywords": ["seedvr2", "seedvr2_7b", "seedvr2_ema_vae"]
    },
    {
      "role_id": "upscale-relayvsr-x2",
      "role_name": "RelayVSR ×2 视频超分",
      "category": "upscale",
      "runtime": "comfyui",
      "description": "RelayVSR ×2 LightX2V 视频超分（INT8 ConvRot）+ Flash ×2 VAE fp32。",
      "usage": "视频×2 超分备选；与 SeedVR2 按镜头 A/B 选用。",
      "keywords": ["relayvsr", "relayvsr_x2", "lightx2v", "relayvsr_flash_vae"]
    },
    {
      "role_id": "upscale-realesrgan-ultrasharp",
      "role_name": "RealESRGAN / 4x-UltraSharp 图像超分",
      "category": "upscale",
      "runtime": "comfyui",
      "description": "传统 ESRGAN 系图像 ×4 超分权重：RealESRGAN_x4plus 与 4x-UltraSharp。",
      "usage": "静态图、封面、道具图放大锐化；不用于视频主干。",
      "keywords": ["realesrgan", "realesrgan_x4plus", "4x-ultrasharp", "ultrasharp"]
    },
    {
      "role_id": "upscale-rife47-framerate",
      "role_name": "RIFE 4.7 视频补帧",
      "category": "upscale",
      "runtime": "comfyui",
      "description": "RIFE 4.7 帧插值模型（rife47.pth），提升视频帧率与动作顺滑度。",
      "usage": "低帧率镜头补帧、慢动作顺滑处理。",
      "keywords": ["rife", "rife47", "frame_interpolation"]
    },
    {
      "role_id": "tts-indextts-2.5",
      "role_name": "IndexTTS 2.5 语音合成",
      "category": "audio-tts",
      "runtime": "indextts",
      "description": "IndexTTS 2.5 多语种 TTS：gpt/codec/s2mel 等组件 + Qwen 0.6B 情感编码器 + w2v-bert + BigVGAN/语义编解码器。",
      "usage": "角色配音、旁白、情绪台词合成；支持音色克隆与中英日韩粤。",
      "keywords": ["indextts", "indextts-2.5", "gpt.pth", "codec.pth", "s2mel.pth", "feat1.pt", "feat2.pt", "wav2vec2bert_stats", "qwen0.6bemo", "bigvgan", "semantic_codec"]
    },
    {
      "role_id": "tts-cosyvoice3-0.5b",
      "role_name": "CosyVoice 3 0.5B 语音合成",
      "category": "audio-tts",
      "runtime": "cosyvoice",
      "description": "CosyVoice 3 0.5B 流式语音合成：llm/flow/hift/speech_tokenizer/campplus 组件 + 空白英文说话人参考。",
      "usage": "音色复刻与流式配音备选；与 IndexTTS 按角色 A/B 选用。",
      "keywords": ["cosyvoice", "cosyvoice3", "cosyvoice3-0.5b", "cosyvoice-blanken", "flow.pt", "hift.pt", "llm.pt", "speech_tokenizer", "campplus"]
    },
    {
      "role_id": "asr-faster-whisper",
      "role_name": "faster-whisper 语音识别",
      "category": "audio-asr",
      "runtime": "faster-whisper",
      "description": "Systran faster-whisper medium / small / tiny 转写模型（HF 缓存与展开目录）。",
      "usage": "台词稿校对、录音转写、字幕生成；medium 主用，small/tiny 低资源快速转写。",
      "keywords": ["faster-whisper", "whisper-medium", "whisper-small", "whisper-tiny", "models--systran", "asr_models", "tiny", "small"]
    },
    {
      "role_id": "encoder-w2v-bert-2.0",
      "role_name": "w2v-BERT 2.0 语音表征编码器",
      "category": "vae-encoder",
      "runtime": "huggingface",
      "description": "facebook w2v-bert-2.0 语音表征模型，供 TTS 前端提取条件特征；D:\\hf-cache 下为无权重空壳，实际权重在 IndexTTS hf_cache。",
      "usage": "语音特征编码（TTS 条件），不单独出音频。",
      "keywords": ["w2v-bert", "w2v-bert-2.0", "models--facebook--w2v-bert-2.0"]
    },
    {
      "role_id": "3d-trellis-2",
      "role_name": "TRELLIS 2 图生 3D",
      "category": "3d",
      "runtime": "comfyui",
      "description": "TRELLIS 2 图生 3D 主干（INT8 ConvRot）+ 形状 VAE + 纹理 VAE；配 DINOv3 ViT-L 条件编码器。",
      "usage": "单图生成角色/道具 3D 网格与纹理；经 run_trellis2.py 提交 ComfyUI 管线。",
      "keywords": ["trellis_2", "trellis-2", "trellis2", "trellis_2_shape_vae", "trellis_2_texture_vae"]
    },
    {
      "role_id": "3d-hunyuan3d-2.1",
      "role_name": "Hunyuan3D 2.1 图生 3D 管线",
      "category": "3d",
      "runtime": "hunyuan3d",
      "description": "混元 3D 2.1 完整管线：DiT v2-1 + PaintPBR v2-1 + VAE v2-1；ComfyUI checkpoints 另有整备 hunyuan_3d_v2.1。",
      "usage": "单图生成 3D 网格/PBR 材质；便携版独立 Python 运行时推理。",
      "keywords": ["hunyuan_3d", "hunyuan3d", "hunyuan3d-2.1", "models--tencent--hunyuan3d-2.1", "hunyuan3d-dit", "hunyuan3d-paintpbr", "hunyuan3d-vae"]
    },
    {
      "role_id": "encoder-dinov2-giant",
      "role_name": "DINOv2 Giant 图像特征编码器",
      "category": "vae-encoder",
      "runtime": "hunyuan3d",
      "description": "facebook dinov2-giant 图像自监督特征编码器，为混元 3D 管线提供条件图像特征。",
      "usage": "3D 生成前置条件提取；不直接出图。",
      "keywords": ["dinov2", "dinov2-giant", "models--facebook--dinov2-giant"]
    },
    {
      "role_id": "encoder-clip-vision-dinov3",
      "role_name": "DINOv3 ViT-L CLIP-Vision 编码器",
      "category": "vae-encoder",
      "runtime": "comfyui",
      "description": "dino_v3_vit_l.safetensors，H3/TRELLIS2 复用的 CLIP-Vision 图像条件编码器。",
      "usage": "视频/3D 工作流的图像条件编码。",
      "keywords": ["dino_v3", "dino-v3", "dino_v3_vit_l", "clip_vision"]
    },
    {
      "role_id": "encoder-llm-vl-text",
      "role_name": "LLM-VL 文本/视觉编码器",
      "category": "vae-encoder",
      "runtime": "comfyui",
      "description": "Qwen2.5-VL 7B FP8、Qwen3-VL 32B NVFP4 AWQ、Qwen3-VL 8B INT8、Qwen3.5 9B i2i 位置编码器，作为扩散/视频主干的文本与视觉条件编码。",
      "usage": "图像/视频工作流加载提示词与参考图条件；模型体积大，需动态卸载。",
      "keywords": ["qwen_2.5_vl", "qwen3vl_32b", "qwen3vl_8b", "qwen3.5_9b", "qwen3vl", "text_encoders", "pe_i2i", "nvfp4", "awq", "fp8_scaled"]
    },
    {
      "role_id": "vae-diffusion-latent",
      "role_name": "扩散 / 视频潜空间 VAE",
      "category": "vae-encoder",
      "runtime": "comfyui",
      "description": "H3 视频/音频 VAE、Qwen-Image VAE、RelayVSR Flash VAE、SeedVR2 EMA VAE 等潜空间编解码器。",
      "usage": "各主干模型潜空间与像素空间互转；缺 VAE 对应工作流无法出片。",
      "keywords": ["video_vae", "audio_vae", "image_vae", "qwen_image_vae", "qwen_image_2.1_vae", "flash_vae", "ema_vae", "vae_bf16", "vae_fp16", "vae_fp32", "vae_int8"]
    },
    {
      "role_id": "vae-approx-preview",
      "role_name": "TAESD/TAEF1 近似预览 VAE",
      "category": "vae-encoder",
      "runtime": "comfyui",
      "description": "taesd/taesdxl/taef1 encoder 与 decoder 共 6 个近似编解码器，用于低分辨率快速预览。",
      "usage": "工作流调试期快速预览，不参与最终出片。",
      "keywords": ["taesd", "taesdxl", "taef1", "vae_approx", "approx"]
    },
    {
      "role_id": "aux-u2net-matting",
      "role_name": "U2Net 抠图 / 背景移除",
      "category": "vae-encoder",
      "runtime": "hunyuan3d",
      "description": "u2net.onnx 前景分割/背景移除模型，供素材抠图与 3D 管线前置处理。",
      "usage": "立绘去背、素材分离；非生成模型。",
      "keywords": ["u2net", "u2net.onnx", "background_removal", "matting"]
    },
    {
      "role_id": "lora-h3-turbo-style",
      "role_name": "H3/Pika 视频加速与风格 LoRA",
      "category": "lora",
      "runtime": "comfyui",
      "description": "H3 图生视频 8 步 / 参考生视频 4 步 / Turbo v4 EMA、Pika H3 Flex 等视频 LoRA。",
      "usage": "压缩视频生成步数、切换风格与参考生视频效果。",
      "keywords": ["lora", "turbo", "8step", "4step", "step600", "fl2v_turbo", "ref2v_turbo", "flex_ref2va", "bf16.safetensors"]
    },
    {
      "role_id": "lora-qwen-image-consistency",
      "role_name": "Qwen-Image 一致性 / 多角度 /  Lightning LoRA",
      "category": "lora",
      "runtime": "comfyui",
      "description": "Qwen-Image 2.1 一致性、Qwen-Edit 2511 Lightning 4 步、多角度生成等图像 LoRA。",
      "usage": "角色跨镜头统一、多角度立绘、编辑加速。",
      "keywords": ["consistency", "lightning", "multiple-angles", "multiple_angles", "qwen-image-2.1-consistency", "qwen-image-edit-2511-lora"]
    },
    {
      "role_id": "node-comfyui-manager",
      "role_name": "ComfyUI-Manager 节点管理器",
      "category": "tool",
      "runtime": "comfyui",
      "description": "ComfyUI 节点包与依赖的安装/更新/禁用管理。",
      "usage": "维护自定义节点版本与依赖。",
      "keywords": ["comfyui-manager", "manager"]
    },
    {
      "role_id": "node-comfyui-gguf",
      "role_name": "ComfyUI-GGUF 量化模型加载",
      "category": "tool",
      "runtime": "comfyui",
      "description": "在原生 ComfyUI 加载 GGUF 量化 DiT/UNet 与量化文本编码器。",
      "usage": "低显存下跑 Qwen-Edit GGUF 等量化主干。",
      "keywords": ["comfyui-gguf", "gguf"]
    },
    {
      "role_id": "node-h3-motion-context",
      "role_name": "H3 Motion Context 镜头衔接",
      "category": "tool",
      "runtime": "comfyui",
      "description": "串联 MiniMax H3 镜头，跨剪辑保持运动/速度/方向与音频连续。",
      "usage": "漫剧多镜头衔接与音画连续。",
      "keywords": ["h3-motion-context", "motion-context", "motion_context"]
    },
    {
      "role_id": "node-drama3panel",
      "role_name": "Drama3Panel 短剧项目面板",
      "category": "tool",
      "runtime": "comfyui",
      "description": "剧本/提示词/资产/视频一屏管理的短剧覆盖面板，配套 AutoDrama V3 技能。",
      "usage": "漫剧项目设定、审核、查看与手改。",
      "keywords": ["drama3panel", "drama-3-panel", "短剧"]
    },
    {
      "role_id": "node-te-man",
      "role_name": "TE_MAN 无限画布创作插件",
      "category": "tool",
      "runtime": "comfyui",
      "description": "本地+在线 API 双线无限画布：分镜/三视图/故事板/素材库/AI 助手/3D 导演台。",
      "usage": "漫剧分镜与素材组织、提示词与画面对比。",
      "keywords": ["te_man", "te-man", "te man"]
    },
    {
      "role_id": "service-blender-mcp",
      "role_name": "Blender MCP 服务（含 HTTP 桥）",
      "category": "tool",
      "runtime": "blender-mcp",
      "description": "mcp-for-blender 2.4.1 stdio + mcp-proxy 0.15.2 HTTP 桥（8765），经 9876 socket 驱动 Blender 5.3。",
      "usage": "Agent 远程建模、材质、场景与导入导出；Watchdog 自愈。",
      "keywords": ["blender-mcp", "blender_mcp", "mcp-for-blender", "run_http_proxy", "blender", "9876", "8765"]
    },
    {
      "role_id": "workflow-trellis2-scripts",
      "role_name": "TRELLIS2 ComfyUI 工作流脚本",
      "category": "tool",
      "runtime": "python",
      "description": "run_trellis2.py + 6 个分辨率 workflow JSON，经 8188 提交 TRELLIS2 图生 3D 管线。",
      "usage": "单图转 3D 的批量脚本入口。",
      "keywords": ["run_trellis2", "workflow_512", "workflow_1024", "workflow_1024raw", "workflow_1536", "workflow_bust1024"]
    },
    {
      "role_id": "tool-ffmpeg",
      "role_name": "ffmpeg / ffprobe 音视频工具链",
      "category": "tool",
      "runtime": "system",
      "description": "9.0 full_build，音视频转码、拼接、抽帧与元信息 probe。",
      "usage": "漫剧成片合流、格式转换与素材处理。",
      "keywords": ["ffmpeg", "ffprobe"]
    }
  ]
}
```

---

## 6. 未被任何扫描器发现、但实际存在的资产

> 对照口径：同时比对 `last_scan.json`（16 条）与 `scan_cache.json`（43 条）。
> 自定义节点本身不被模型扫描器枚举；LoRA / VAE / 文本编码器 / 补帧模型多落在 ComfyUI 子目录，最新一次生命周期扫描（last_scan）只识别到主干大模型，组件级大量漏收。

### 6.1 两份扫描都未收录（last_scan ❌ 且 cache ❌）

| 资产 | 路径 | 说明 |
|---|---|---|
| IndexTTS 旧快照副本整套（40 文件，10.22 GB） | `D:\AItools\IndexTTS\checkpoints` | 路径不在任何扫描根（扫描根为 `D:\AItools\models`）；与 `models\IndexTTS-2.5`（47 文件）重复，属冗余快照 |
| TTS 内部组件：bigvgan（0.42 GB）、semantic_codec（0.17 GB） | `D:\AItools\models\IndexTTS-2.5\hf_cache` | 仅以父目录形式被记录，组件级编码器 / 声码器未识别 |
| ComfyUI vae_approx 6 个 TAESD/TAEF1 近似编解码器 | `ComfyUI\models\vae_approx` | taef1 encoder/decoder、taesd encoder/decoder、taesdxl encoder/decoder；历史深扫也未收录 |
| ComfyUI 自定义节点 5 个 | `ComfyUI\custom_nodes` | Manager / GGUF / H3-Motion-Context / Drama3Panel / TE_MAN；模型扫描器不枚举节点包 |
| TRELLIS2 工作流脚本与 6 个 workflow JSON | `D:\AItools\TRELLIS2` | 脚本与工作流模板，非模型权重，扫描器未收录 |
| HY3D2 便携版运行时与代码目录 | `D:\AItools\HY3D2\Hunyuan3D2_WinPortable`（`python_standalone` 10.06 GB、`Hunyuan3D-2`、`Hunyuan3D-2-vanilla`、`WinScripts-GUI/Legacy`） | 推理运行时与脚本，非权重资产 |
| HY3D2 构建/工作目录 | `D:\AItools\HY3D2_setup`（0.37 GB，1872 文件）、`D:\AItools\HY3D2\work`（0.29 GB，131 文件） | 编译脚本、依赖与出图/调试产物，非模型权重 |
| 技能 / 暂存 / 素材源码目录 | `D:\AItools\skills-src`、`staging`、`_drama3panel_src`、`ref_library`、`wheels`、`pylibs`、`node-global` | Agent 技能源码、依赖与素材留存，未被模型扫描覆盖 |

### 6.2 仅历史深扫（scan_cache）收录、last_scan 生命周期扫描漏掉的资产

| 类别 | 漏掉的资产 |
|---|---|
| LoRA（7） | minimax_h3_fl2v_turbo_8step、minimax_h3_ref2v_turbo_4step、minimax_h3_turbo_v4_step600_ema、pika_h3_flex_ref2va、qwen-image-2.1-consistency、Qwen-Image-Edit-2511-Lightning-4steps、qwen-image-edit-2511-multiple-angles-lora |
| VAE / 编码器（16） | dino_v3_vit_l；qwen_2.5_vl_7b_fp8、qwen3.5_9b_pe_i2i、qwen3vl_32b_nvfp4_awq、qwen3vl_8b_int8；minimax_h3_audio_vae_fp32、minimax_h3_video_vae_fp16、minimax_h3_video_vae_int8、qwen_image_2.1_vae_bf16、qwen_image_vae、relayvsr_flash_vae_x2、seedvr2_ema_vae_fp16、trellis_2_shape_vae_bf16、trellis_2_texture_vae_bf16；dinov2-giant ×2 副本 |
| 图像 / 视频编辑主干（1） | qwen-image-edit-2511-Q4_K_M.gguf（11.96 GB，GGUF） |
| 超分 / 补帧（4） | rife47.pth、4x-UltraSharp.pth、RealESRGAN_x4plus.pth（ComfyUI）、HY3D2 内置 RealESRGAN_x4plus.pth |
| 3D 辅助（2） | extras/u2net.onnx、Hunyuan3D-2.1 便携管线整套（13.88 GB） |
| TTS 组件（部分） | CosyVoice flow/llm/hift/speech_tokenizer/campplus；IndexTTS gpt/codec/s2mel/feat1/feat2/wav2vec2bert_stats（仅父目录命中，组件未单列） |

### 6.3 扫描覆盖度备注

- `last_scan.json` 只识别主干模型与 ASR/TTS 目录级资产；**LoRA、VAE、文本·视觉编码器、补帧与图像超分权重基本未被最新生命周期扫描收录**，向导若只依赖 last_scan 会误判「缺组件」。
- `scan_cache.json` 对 ComfyUI 权重覆盖较全（43 条），但未覆盖脚本工作流、自定义节点、便携运行时与 `D:\AItools\IndexTTS\checkpoints` 副本。
- 空根目录 `D:\models`、`F:\llm-models` 与 `D:\hf-cache\hub` 下的 w2v-bert 空壳，扫描器已登记存在性，但无实际权重，不应计入可用模型。
