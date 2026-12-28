# 本地模型扫描示例（离线演示）

本目录演示 `local_ai_hub.scanner` 如何发现本机权重并与目录模型匹配。

## 运行方式

```powershell
set PYTHONPATH=src
python examples/sample_local_scan/scan_temp.py
```

脚本在系统临时目录下构造一个**合成的 ComfyUI 模型根目录**，只写入极小的占位文件（每个 11 字节），不提交、不下载任何大模型权重：

```
<tmp>/ComfyUI_models/
├── checkpoints/ltx-video-2b.safetensors
├── diffusion_models/qwen-image-edit-2511-Q4_K_M.gguf
└── upscale_models/
    ├── seedvr2_7b_int8_convrot.safetensors
    ├── seedvr2_ema_vae_fp16.safetensors
    └── relayvsr_x2_lightx2v_int8_convrot.safetensors
```

扫描后用目录里的 `local_match.patterns` 做文件名匹配，输出「已命中模型」与「未匹配条目」。

## 扫描规则（与源码一致）

- **权重后缀**：`.gguf` / `.safetensors` / `.ckpt` / `.pt` / `.pth` / `.bin` / `.onnx`。
- **体积阈值**：默认单文件 ≥ 10 MB 才计入；演示脚本在进程内把 `scanner.MIN_WEIGHT_BYTES` 降到 1，避免生成大文件。
- **跳过目录**：`.git`、`node_modules`、`__pycache__`、`.venv`、`outputs`、`custom_nodes`、`.cache` 等。
- **ComfyUI 子目录**：`checkpoints`、`diffusion_models`、`unet`、`text_encoders`、`vae`、`loras`、`clip_vision`、`upscale_models`、`audio_encoders`、`frame_interpolation`。
- **匹配要求**：目录模型配置的**每条 pattern** 都至少命中一个扫描文件，模型才记为「本机已安装」；缺任一 pattern 则不安装。
- **只读**：扫描器只读取目录元数据与文件名，不会移动或删除任何文件。

## 指向真实模型目录

真实使用时，扫描根目录可通过环境变量 `LAH_MODEL_ROOTS` 指定（分号分隔），或在 API / CLI 调用时显式传入：

```powershell
$env:LAH_MODEL_ROOTS = "D:\ComfyUI\ComfyUI_windows_portable\ComfyUI\models;E:\llm\models"
python -m local_ai_hub scan --json
```

> 注意：本示例目录不提交任何模型权重；`output/` 下的 JSON 由 `examples/custom_hardware_plan.py` 生成。
