"""Hardware-driven personalized recommendation engine (v0.21.0).

The legacy four-tier plans remain available for compatibility.  This module
adds a second, hardware-first layer that looks at the identified GPU model,
architecture, backend, real VRAM (total and free), system RAM, CPU, disk,
OS, multi-GPU and integrated-GPU presence, and returns concrete per-scenario
advice for text / image / video / audio / upscale / 3D.
"""

from __future__ import annotations

from typing import Any

from .gpu_catalog import format_vram, identify_gpu, load_gpu_catalog, vendor_label
from .h3_reference import (
    H3_NVFP4_DISPLAY_NAME,
    H3_NVFP4_QUANT,
    is_8gb_class_cuda,
    supports_8gb_h3_nvfp4,
)

STATUS_LABELS = {
    "run": "可直接跑",
    "degrade": "需降级",
    "avoid": "不建议",
    "cpu_fallback": "CPU 兜底",
}
STATUS_TONES = {"run": "green", "degrade": "amber", "avoid": "red", "cpu_fallback": "gray"}

SCENARIO_ORDER: list[tuple[str, str]] = [
    ("text", "文本对话 / 写作"),
    ("image", "图像生成与编辑"),
    ("video", "视频生成"),
    ("audio", "语音合成与识别"),
    ("upscale", "画质修复与超分"),
    ("3d", "3D 生成"),
]

BAND_LABELS = {
    "4gb": "≤4GB 亮机卡 / 核显",
    "6gb": "6GB 入门",
    "8gb": "6–8GB 入门（8GB）",
    "12gb": "12GB 中端",
    "16gb": "16GB 甜点 / 高端",
    "24gb": "24GB 高端",
    "32gb": "32GB 专业",
    "48gb": "48–64GB 工作站",
    "96gb": "80–96GB+ 旗舰 / 服务器",
    "igpu": "核显 / 共享内存（CPU 兜底）",
    "cpu": "纯 CPU（无独立显卡）",
}

BAND_SCORES = {
    "igpu": 12,
    "cpu": 8,
    "4gb": 16,
    "6gb": 26,
    "8gb": 35,
    "12gb": 46,
    "16gb": 56,
    "24gb": 69,
    "32gb": 77,
    "48gb": 87,
    "96gb": 97,
}

LEGACY_TIER = {
    "4gb": "easy",
    "6gb": "easy",
    "8gb": "balanced",
    "12gb": "balanced",
    "16gb": "hard",
    "24gb": "extreme",
    "32gb": "extreme",
    "48gb": "extreme",
    "96gb": "extreme",
    "igpu": "easy",
    "cpu": "easy",
}

NO_OFFLOAD = "不需要（全显存驻留）"
SINGLE = "单任务（并发 1）"


def _r(
    status: str,
    model: str,
    quant: str,
    context: int | None,
    offload: str,
    ssd: bool,
    concurrency: str,
    note: str,
    alternative: str = "",
) -> dict[str, Any]:
    return {
        "status": status,
        "model": model,
        "quant": quant,
        "context": context,
        "offload": offload,
        "ssd_stream": ssd,
        "ssd_note": "需要（模型 + 缓存超过显存/内存，需充足可用磁盘）" if ssd else "不需要",
        "concurrency": concurrency,
        "note": note,
        "alternative": alternative,
    }


def _band_profiles() -> dict[str, dict[str, dict[str, Any]]]:
    return {
        "6gb": {
            "text": _r(
                "run",
                "Qwen3.5 4B",
                "Q4_K_M",
                8192,
                NO_OFFLOAD,
                False,
                SINGLE,
                "2.9GB 权重 + 缓存可稳落 6GB；9B（5.68GB）加载后余量极少，容易挤爆显存",
                "Qwen3.5 9B 可试：4K 上下文 + 少量 CPU offload，频繁 OOM 就退回 4B",
            ),
            "image": _r(
                "degrade",
                "Stable Diffusion XL Base 1.0",
                "fp16",
                None,
                "开启 VAE tiling，必要时 1–2GB CPU offload",
                False,
                SINGLE,
                "6GB 是 SDXL 最低线：降到 768×768，关闭浏览器/游戏再出图；Qwen-Image 不建议",
                "先用 SDXL 768 单张，稳定后再试 1024",
            ),
            "video": _r(
                "degrade",
                "LTX-Video 2B",
                "fp8",
                None,
                "VAE 解码阶段 CPU offload",
                False,
                SINGLE,
                "512×288 短片；Wan 2.2 5B（14GB）在 6GB 上会 OOM，不建议",
                "LTX-Video 2B 短片段试水",
            ),
            "audio": _r(
                "run",
                "CosyVoice 3 0.5B + faster-whisper medium",
                "fp16 + CTranslate2 int8",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "语音合成与识别都能跑；IndexTTS 2.5（10.2GB）不建议",
                "faster-whisper small 更省显存",
            ),
            "upscale": _r(
                "degrade",
                "RealESRGAN x4plus",
                "pth fp16",
                None,
                "关闭后台程序，分块处理",
                False,
                SINGLE,
                "RealESRGAN 可跑；SeedVR2 7B INT8（8.4GB）6GB 会 OOM；RIFE 4.7 补帧可直接跑",
                "RealESRGAN x4plus（比 SeedVR2 更稳）",
            ),
            "3d": _r(
                "degrade",
                "TripoSR",
                "fp16",
                None,
                "少量 CPU offload（约 1GB）",
                False,
                SINGLE,
                "TripoSR 1.8GB 可出基础网格；TRELLIS 2 INT8 需 8GB，6GB 会 OOM",
                "TripoSR 快速草模",
            ),
        },
        "8gb": {
            "text": _r(
                "run",
                "Qwen3.5 9B",
                "Q4_K_M",
                8192,
                "无需 CPU offload（关闭占显存程序后可全显存驻留）",
                False,
                "单任务生成（可并行 2 路短对话）",
                "5.68GB 权重 + 8K KV 缓存可落在 8GB 显存；同时开图像/视频会抢占显存",
                "Gemma4 E4B（Q4_0）更省资源；Qwen3.5 4B 适合多任务并行",
            ),
            "image": _r(
                "run",
                "Stable Diffusion XL Base 1.0",
                "fp16",
                None,
                "无需 offload；大分辨率开 tiled VAE",
                False,
                SINGLE,
                "1024×1024 单张可跑；不要与视频/3D 同时开；Qwen-Image 2.1 INT8（16.2GB）不建议",
                "SDXL 1024 单张；8GB 内最稳的图像方案",
            ),
            "video": _r(
                "degrade",
                "LTX-Video 2B",
                "fp8",
                None,
                "VAE 解码阶段 CPU offload（约 1GB）",
                False,
                SINGLE,
                "768×512、≤121 帧短片；Wan 2.2 5B 最低 8GB 但余量不足，容易 OOM，不建议作为首选",
                "LTX-Video 2B 低分辨率短片",
            ),
            "audio": _r(
                "run",
                "CosyVoice 3 0.5B + faster-whisper medium",
                "fp16 + CTranslate2 int8",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "语音合成与识别都可直接跑；IndexTTS 2.5（10.2GB）需 offload，不建议首选",
                "IndexTTS 2.5（需降级 + CPU offload）",
            ),
            "upscale": _r(
                "degrade",
                "SeedVR2 7B Video Upscaler",
                "INT8 ConvRot",
                None,
                "开启分块推理 + VAE CPU offload（或先用 RealESRGAN）",
                False,
                SINGLE,
                "SeedVR2 降到 480p 输入/短片；RealESRGAN x4plus 可直接跑；交付级 1080p 升 2K 建议 16GB+",
                "RealESRGAN x4plus（可直接跑）",
            ),
            "3d": _r(
                "degrade",
                "TRELLIS 2 INT8",
                "INT8 ConvRot",
                None,
                "关闭后台并预留 ≥1GB；纹理 VAE 可回退 CPU offload",
                False,
                SINGLE,
                "512³ 基础网格可试；Hunyuan3D 2.1（25GB）不建议；TripoSR 可直接跑",
                "TripoSR（1.8GB，可直接跑）",
            ),
        },
        "12gb": {
            "text": _r(
                "run",
                "Gemma 4 12B",
                "QAT GGUF Q4_0",
                16384,
                NO_OFFLOAD,
                False,
                "单任务生成（可并行 2 路短对话）",
                "6.98GB 权重全显存驻留；Qwen3.8 27B（12.04GB）无余量，不建议作为首选",
                "Qwen3.5 9B 更快；Qwen3.8 27B 可试 4K + 少量 offload",
            ),
            "image": _r(
                "run",
                "Stable Diffusion XL Base 1.0",
                "fp16",
                None,
                "无需 offload；大分辨率开 tiled VAE",
                False,
                SINGLE,
                "SDXL 1024 稳定全显存；Qwen-Image 2.1 INT8 可试用，但需 3–4GB CPU offload",
                "Qwen-Image 2.1 INT8（需降级 + CPU offload）",
            ),
            "video": _r(
                "degrade",
                "Wan 2.2 TI2V 5B",
                "fp8（可换 Q4 GGUF）",
                None,
                "约 3–5GB CPU offload / 分块 VAE",
                False,
                SINGLE,
                "480p 短片段；LTX-Video 2B 可直接跑；MiniMax H3 建议用 NVFP4 + turbo LoRA + tela 配方，内存 ≥32GB 更稳",
                "LTX-Video 2B（可直接跑）；MiniMax H3 Ref2VA 33B NVFP4 + tela",
            ),
            "audio": _r(
                "degrade",
                "IndexTTS 2.5",
                "fp16 / pt 权重",
                None,
                "约 1–2GB CPU offload",
                False,
                SINGLE,
                "CosyVoice 3 + faster-whisper medium 可直接跑；IndexTTS 2.5 需降级",
                "CosyVoice 3 0.5B（可直接跑）",
            ),
            "upscale": _r(
                "degrade",
                "SeedVR2 7B Video Upscaler",
                "INT8 ConvRot",
                None,
                "约 1–2GB CPU offload / 分块推理",
                False,
                SINGLE,
                "SeedVR2 720p 输出短片；RealESRGAN 批量可直接跑；RelayVSR ×2 可试",
                "RealESRGAN x4plus（可直接跑）",
            ),
            "3d": _r(
                "run",
                "TRELLIS 2 INT8",
                "INT8 ConvRot",
                None,
                "无需 offload（关闭后台后留足余量）",
                False,
                SINGLE,
                "512³ 网格 + 基础纹理；Hunyuan3D 2.1（25GB）不建议；TripoSR 更快",
                "TripoSR（快速草模）",
            ),
        },
        "16gb": {
            "text": _r(
                "run",
                "Qwen3.8 27B",
                "UD-IQ3_S",
                16384,
                NO_OFFLOAD,
                False,
                "单任务生成（可并行 2 路短对话）",
                "12.04GB 权重 + 16K 上下文全显存驻留；35B-A3B（17.7GB）需 2–4GB offload，不作首选",
                "Qwen3.6 35B-A3B（UD-Q4_K_M，需少量 CPU offload）；Qwen3.5 9B 更快",
            ),
            "image": _r(
                "degrade",
                "Qwen-Image 2.1 INT8",
                "INT8 ConvRot + Qwen3.5-9B 文本编码器",
                None,
                "约 1–2GB CPU offload / 顺序卸载；或退回 SDXL 全显存",
                False,
                SINGLE,
                "16.2GB 模型略超 16GB 显存，需顺序卸载；SDXL 可直接跑；Qwen-Image-Edit 2511（21GB）不建议",
                "Stable Diffusion XL Base 1.0（可直接跑）",
            ),
            "video": _r(
                "run",
                "Wan 2.2 TI2V 5B",
                "fp8（可换 Q4 GGUF）",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "14GB 权重全显存，720p 5 秒单段；一次只跑一个任务；MiniMax H3 改用 NVFP4 + turbo LoRA + tela 配方"
                "（主模型约 11.95GB），32GB 内存起实测零写盘",
                "MiniMax H3 Ref2VA 33B NVFP4 + tela（32GB 内存零写盘）；LTX-Video 2B（草稿）",
            ),
            "audio": _r(
                "run",
                "IndexTTS 2.5 + CosyVoice 3 0.5B",
                "fp16 / pt 权重",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "IndexTTS 2.5（10.2GB）与 CosyVoice 3 全显存；可顺序切换，不要同时加载",
                "CosyVoice 3 0.5B（轻量快速）",
            ),
            "upscale": _r(
                "run",
                "SeedVR2 7B Video Upscaler",
                "INT8 ConvRot + EMA VAE fp16",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "960×540 出片 → ×2 升 1920×1080，单段视频；RelayVSR ×2 可流式处理长视频",
                "RelayVSR ×2（长视频更省显存）",
            ),
            "3d": _r(
                "run",
                "TRELLIS 2 INT8",
                "INT8 ConvRot",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "512–768 精细网格；Hunyuan3D 2.1（25GB）需 offload，不作首选；TripoSR 更快",
                "TripoSR（快速草模）；Hunyuan3D 2.1（需降级）",
            ),
        },
        "24gb": {
            "text": _r(
                "run",
                "Qwen3.6 35B-A3B",
                "UD-Q4_K_M",
                32768,
                NO_OFFLOAD,
                False,
                "单任务生成（可并行 2 路短对话）",
                "17.73GB 权重 + 32K 上下文全显存驻留；MoE 激活小、速度好；无需 CPU offload",
                "Qwen3.8 27B（UD-IQ3_S）更省显存；Qwen4 35B-A3B（AD-IQ2_XS，24.2GB）余量偏小",
            ),
            "image": _r(
                "run",
                "Qwen-Image 2.1 INT8",
                "INT8 ConvRot",
                None,
                NO_OFFLOAD,
                False,
                "单张串行（避免与视频同时开）",
                "16.2GB 全显存；Qwen-Image-Edit 2511（21GB）也可全显存；SDXL 可并行做草稿",
                "Qwen-Image-Edit 2511（Q4_K_M，21GB）",
            ),
            "video": _r(
                "run",
                "MiniMax H3 Ref2VA 33B",
                H3_NVFP4_QUANT,
                None,
                "系统内存流式（tela --vram-budget 8gb --spark on）；页面文件保持开启",
                False,
                "单任务（轻量草稿可并行 2 个 LTX）",
                "NVFP4 主模型约 11.95GB + turbo LoRA 1.82GB（:1:branch）；32GB 内存下实测零写盘，"
                "960×544 / 107 帧 / 4 步单镜约 67–84 秒；无需 SSD 流式",
                "Wan 2.2 TI2V 5B（更轻）；LTX-Video 2B 草稿",
            ),
            "audio": _r(
                "run",
                "IndexTTS 2.5 + CosyVoice 3 0.5B",
                "fp16 / pt 权重",
                None,
                NO_OFFLOAD,
                False,
                "批量 2 或顺序切换",
                "两款语音模型可全显存；长音频分段处理更稳",
                "CosyVoice 3 0.5B（更轻）",
            ),
            "upscale": _r(
                "run",
                "SeedVR2 7B Video Upscaler",
                "INT8 ConvRot + EMA VAE fp16",
                None,
                NO_OFFLOAD,
                False,
                "单段 1080p，或批量 2 段短片",
                "1080p ×2 全显存；RelayVSR ×2 适合长视频流水线",
                "RelayVSR ×2（长视频更省显存）",
            ),
            "3d": _r(
                "run",
                "TRELLIS 2 INT8",
                "INT8 ConvRot",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "TRELLIS 2 全显存出 512–768 精细网格；Hunyuan3D 2.1（25GB）略超 24GB，可小 offload 试跑",
                "Hunyuan3D 2.1（需少量 CPU offload）",
            ),
        },
        "32gb": {
            "text": _r(
                "run",
                "Qwen4 35B-A3B",
                "AD-IQ2_XS",
                32768,
                NO_OFFLOAD,
                False,
                "单任务生成（可并行 2–3 路短对话）",
                "24.23GB 权重全显存 + 32K 上下文；想上 64K 选 Qwen3.6 35B-A3B UD-Q4_K_M",
                "Qwen3.6 35B-A3B（UD-Q4_K_M，64K 上下文，全显存）；Qwen3.8 27B 更快",
            ),
            "image": _r(
                "run",
                "Qwen-Image-Edit 2511",
                "GGUF Q4_K_M + Lightning 4-step LoRA",
                None,
                NO_OFFLOAD,
                False,
                "批量 2 张或单张高分辨率",
                "21GB 全显存，1536–2048 单张/双批；Qwen-Image 2.1 INT8 同样全显存",
                "Qwen-Image 2.1 INT8（文字渲染更稳）",
            ),
            "video": _r(
                "degrade",
                "MiniMax H3 Ref2VA 33B",
                H3_NVFP4_QUANT,
                None,
                "系统内存流式（tela --vram-budget 8gb --spark on）；页面文件保持开启",
                False,
                SINGLE,
                "NVFP4 主模型约 11.95GB + turbo LoRA 1.82GB；32GB 内存下实测零写盘，"
                "960×544 / 107 帧 / 4 步单镜约 67–84 秒；32GB 显存仍标为降级尝鲜，Wan 2.2 5B 720p 可直接跑",
                "Wan 2.2 TI2V 5B（可直接跑）",
            ),
            "audio": _r(
                "run",
                "IndexTTS 2.5 + CosyVoice 3 0.5B",
                "fp16 / pt 权重",
                None,
                NO_OFFLOAD,
                False,
                "批量 2–4 或顺序切换",
                "全部语音模型全显存；长文本分段批量合成",
                "faster-whisper medium（ASR 批处理）",
            ),
            "upscale": _r(
                "run",
                "SeedVR2 7B Video Upscaler",
                "INT8 ConvRot + EMA VAE fp16",
                None,
                NO_OFFLOAD,
                False,
                "1080p ×2 批量 2 段",
                "全显存处理 1080p 2×；4K 输出建议 48GB 档",
                "RelayVSR ×2（长视频）",
            ),
            "3d": _r(
                "run",
                "Hunyuan3D 2.1",
                "fp16 双栈",
                None,
                NO_OFFLOAD,
                False,
                SINGLE,
                "25GB 管线全显存；TRELLIS 2 INT8 也可全显存，两者串行跑",
                "TRELLIS 2 INT8（更轻，512–768 网格）",
            ),
        },
        "48gb": {
            "text": _r(
                "run",
                "Qwen4 35B-A3B Uncensored（本机 AD-IQ3_S）",
                "AD-IQ3_S（Q3 动态量化，2 分片）",
                65536,
                NO_OFFLOAD,
                False,
                "单任务生成（可并行 3 路短对话）",
                "29.8GB 权重 + 64K 上下文全显存驻留；无需任何 CPU offload 或 SSD 流式",
                "Qwen4 35B-A3B（AD-IQ2_XS，24.2GB，可留更多 KV 余量）；Qwen3.6 35B-A3B（64K）",
            ),
            "image": _r(
                "run",
                "Qwen-Image-Edit 2511",
                "GGUF Q4_K_M + Lightning 4-step LoRA",
                None,
                NO_OFFLOAD,
                False,
                "批量 2 张（或高分辨率单张）",
                "21GB 全显存，1536–2048 高分辨率/双批；Qwen-Image 2.1 INT8 全显存；无需 tiled VAE",
                "Qwen-Image 2.1 INT8；SDXL 批量草稿",
            ),
            "video": _r(
                "run",
                "MiniMax H3 Ref2VA 33B",
                H3_NVFP4_QUANT,
                None,
                NO_OFFLOAD,
                False,
                "单任务（重任务）；轻量 Wan 2.2 可并行 2 路",
                "NVFP4 主模型约 11.95GB + turbo LoRA 1.82GB；32GB 内存实测零写盘，"
                "960×544 / 107 帧 / 4 步单镜约 67–84 秒；无需 SSD 流式；同时开图像生成会挤占显存",
                "Wan 2.2 TI2V 5B（批量、更轻）；LTX 2B 草稿",
            ),
            "audio": _r(
                "run",
                "IndexTTS 2.5 + CosyVoice 3 0.5B",
                "fp16 / pt 权重",
                None,
                NO_OFFLOAD,
                False,
                "批量 4 或并行合成",
                "全部语音模型全显存；支持批量配音与识别流水线",
                "faster-whisper medium（ASR 批处理）",
            ),
            "upscale": _r(
                "run",
                "SeedVR2 7B Video Upscaler",
                "INT8 ConvRot + EMA VAE fp16",
                None,
                NO_OFFLOAD,
                False,
                "1080p→2160p 单段或 1080p 批量 2 段",
                "全显存做 1080p→4K 或批量超分；无需分块/offload",
                "RelayVSR ×2（长视频批量）",
            ),
            "3d": _r(
                "run",
                "Hunyuan3D 2.1 + TRELLIS 2 INT8",
                "fp16 双栈 + INT8 ConvRot",
                None,
                NO_OFFLOAD,
                False,
                "批量 2 或串行切换",
                "两套 3D 管线都可全显存跑高精度纹理；无需 offload/SSD 流式",
                "TRELLIS 2 单跑（更快）",
            ),
        },
        "96gb": {
            "text": _r(
                "run",
                "Qwen4 35B-A3B Uncensored（本机 AD-IQ3_S）",
                "AD-IQ3_S（Q3 动态量化，2 分片）",
                131072,
                NO_OFFLOAD,
                False,
                "并发 4–8 路短对话（或 2–3 路长上下文）",
                "29.8GB 权重 + 128K 上下文仍全显存驻留；无需 offload 或 SSD 流式；服务器/旗舰卡可留余量给多路并发",
                "Qwen3.6 35B-A3B（UD-Q4_K_M）多并发；更大 70B 级模型可在 Ollama 中另行评估",
            ),
            "image": _r(
                "run",
                "Qwen-Image-Edit 2511",
                "GGUF Q4_K_M + Lightning 4-step LoRA",
                None,
                NO_OFFLOAD,
                False,
                "批量 4–8 张（2048 级分辨率）",
                "全显存高分辨率批量生成；无需 tiled VAE / offload；适合队列式出图",
                "Qwen-Image 2.1 INT8 批量；SDXL 高速草稿",
            ),
            "video": _r(
                "run",
                "MiniMax H3 Ref2VA 33B",
                H3_NVFP4_QUANT,
                None,
                NO_OFFLOAD,
                False,
                "并发 2 路短视频（或单路长片段）",
                "NVFP4 主模型约 11.95GB + turbo LoRA 1.82GB；32GB 内存实测零写盘，"
                "960×544 / 107 帧 / 4 步单镜约 67–84 秒；可做长片段与多路排队；无需 SSD 流式",
                "Wan 2.2 TI2V 5B 批量；LTX 2B 草稿",
            ),
            "audio": _r(
                "run",
                "IndexTTS 2.5 + CosyVoice 3 0.5B",
                "fp16 / pt 权重",
                None,
                NO_OFFLOAD,
                False,
                "批量 8 或并行合成",
                "全显存多路语音合成/识别；适合批量配音流水线",
                "faster-whisper medium（ASR 批处理）",
            ),
            "upscale": _r(
                "run",
                "SeedVR2 7B Video Upscaler",
                "INT8 ConvRot + EMA VAE fp16",
                None,
                NO_OFFLOAD,
                False,
                "4K 输出/批量 4 段",
                "全显存 4K 级超分与批量处理；无需分块/offload/SSD 流式",
                "RelayVSR ×2（超长视频批量）",
            ),
            "3d": _r(
                "run",
                "Hunyuan3D 2.1 + TRELLIS 2 INT8",
                "fp16 双栈 + INT8 ConvRot",
                None,
                NO_OFFLOAD,
                False,
                "批量 4 或并行两套管线",
                "高精度 3D 批量生成，两套管线均可全显存驻留；无需 offload/SSD 流式",
                "TRELLIS 2 批量（更快）",
            ),
        },
        "4gb": {
            "text": _r(
                "degrade",
                "Qwen3.5 4B",
                "Q4_K_M",
                4096,
                "少量 CPU offload（约 0.5–1GB）",
                False,
                SINGLE,
                "4GB 亮机卡：4B + 4K 最稳；9B 会 OOM；关闭浏览器硬件加速可释放显存",
                "Gemma 4 E2B（QAT Q4_0，更省资源）",
            ),
            "image": _r(
                "avoid",
                "Stable Diffusion XL Base 1.0",
                "fp16",
                None,
                "—",
                False,
                "—",
                "SDXL 最低 6GB；4GB 跑图像生成会 OOM，不建议在本机出图",
                "可改用在线/其他设备；本机不推荐",
            ),
            "video": _r(
                "avoid",
                "LTX-Video 2B",
                "fp8",
                None,
                "—",
                False,
                "—",
                "LTX 最低 6GB，4GB 会 OOM；视频生成不建议",
                "用 CPU 跑视频不现实，建议跳过",
            ),
            "audio": _r(
                "degrade",
                "faster-whisper small + CosyVoice 3 0.5B",
                "CTranslate2 int8 / fp16",
                None,
                "语音模型顺序加载，必要时 CPU offload",
                False,
                SINGLE,
                "ASR small 很轻可跑；CosyVoice 3 可试但需关闭其他显存占用；IndexTTS 不建议",
                "faster-whisper small（CPU 也可）",
            ),
            "upscale": _r(
                "degrade",
                "RealESRGAN x4plus",
                "pth fp16",
                None,
                "分块处理",
                False,
                SINGLE,
                "RealESRGAN 轻量可跑；SeedVR2 7B（8.4GB）不建议；RIFE 4.7 补帧可跑",
                "RIFE 4.7 补帧（更轻）",
            ),
            "3d": _r(
                "avoid",
                "TripoSR",
                "fp16",
                None,
                "—",
                False,
                "—",
                "3D 生成最低 4–6GB，4GB 无安全余量，不建议在本机跑 3D",
                "可改用其他设备或云服务",
            ),
        },
    }


def _cpu_text(ram_total: float) -> dict[str, Any]:
    if ram_total >= 32:
        model, size, ctx = "Qwen3.6 35B-A3B", "17.7GB", 16384
    elif ram_total >= 16:
        model, size, ctx = "Qwen3.5 9B", "5.68GB", 8192
    elif ram_total >= 8:
        model, size, ctx = "Qwen3.5 4B", "2.9GB", 4096
    else:
        model, size, ctx = "Gemma 4 E2B", "2.6GB", 2048
    return _r(
        "cpu_fallback",
        model,
        "Q4_K_M / QAT Q4_0",
        ctx,
        f"系统内存常驻（约 {size}），不占独立显存",
        False,
        SINGLE,
        "无独立显卡/核显：仅建议轻量文本；出字速度取决于 CPU 与内存带宽",
        "Qwen3.5 4B（更快）或 Gemma 4 E2B（更省内存）",
    )


def _fallback_profile(*, integrated: bool, ram_total: float) -> dict[str, dict[str, Any]]:
    text = _cpu_text(ram_total)
    if integrated:
        text = dict(text)
        text["note"] = (
            "核显共享系统内存，不能当独立显存；仅建议轻量文本（CPU/共享内存兜底），图像/视频/3D 不建议在核显上硬跑"
        )
    return {
        "text": text,
        "image": _r(
            "avoid",
            "Stable Diffusion XL Base 1.0",
            "fp16",
            None,
            "—",
            False,
            "—",
            "核显/纯 CPU 跑图像生成耗时极长且容易爆内存，不建议",
            "图像生成建议使用 6GB 以上独显设备",
        ),
        "video": _r(
            "avoid",
            "LTX-Video 2B",
            "fp8",
            None,
            "—",
            False,
            "—",
            "视频生成需要独立显存，核显/CPU 不建议",
            "跳过视频生成，或换有独显的电脑",
        ),
        "audio": _r(
            "cpu_fallback",
            "faster-whisper small + CosyVoice 3 0.5B",
            "CTranslate2 int8 / fp16",
            None,
            "系统内存/CPU 运行；大音频分段处理",
            False,
            SINGLE,
            "语音识别可在 CPU 上跑；语音合成建议先试短文本，速度较慢",
            "faster-whisper small（CPU 兜底）",
        ),
        "upscale": _r(
            "cpu_fallback",
            "RealESRGAN x4plus",
            "pth fp16",
            None,
            "CPU 运行，分块处理",
            False,
            SINGLE,
            "RealESRGAN 图片超分可 CPU 兜底（较慢）；SeedVR2 视频超分不建议",
            "RealESRGAN x4plus（CPU 慢速兜底）",
        ),
        "3d": _r(
            "avoid",
            "TripoSR",
            "fp16",
            None,
            "—",
            False,
            "—",
            "3D 生成对显存/算力要求高，核显/纯 CPU 不建议",
            "建议使用 8GB 以上独显设备",
        ),
    }


def _capacity_band(
    vram_total: float,
    ram_total: float,
    *,
    integrated: bool,
    unified: bool,
    cpu_only: bool,
) -> tuple[str, float]:
    if cpu_only or (integrated and not unified):
        return "igpu" if integrated else "cpu", 0.0
    pool = vram_total if not unified else max(0.0, ram_total * 0.7 - 1.0)
    if pool <= 0:
        return ("cpu" if not integrated else "igpu"), 0.0
    if pool <= 4.0:
        return "4gb", pool
    if pool <= 6.0:
        return "6gb", pool
    if pool <= 8.5:
        return "8gb", pool
    if pool <= 12.5:
        return "12gb", pool
    if pool <= 16.5:
        return "16gb", pool
    if pool <= 24.5:
        return "24gb", pool
    if pool <= 32.5:
        return "32gb", pool
    if pool <= 64.5:
        return "48gb", pool
    return "96gb", pool


def _normalize_hardware(hardware: dict[str, Any]) -> dict[str, Any]:
    hw = hardware if isinstance(hardware, dict) else {}
    acc = hw.get("accelerator") or {}
    gpus = [g for g in (hw.get("gpus") or []) if isinstance(g, dict)]
    memory = hw.get("memory") or {}
    cpu = hw.get("cpu") or {}
    disks = [d for d in (hw.get("disks") or []) if isinstance(d, dict)]
    data_disk = (
        hw.get("data_disk")
        or hw.get("model_disk")
        or (max(disks, key=lambda d: float(d.get("free_gb") or 0)) if disks else {})
    )

    primary: dict[str, Any] | None = None
    primary_name = str(acc.get("primary_gpu") or "")
    if primary_name:
        for gpu in gpus:
            if str(gpu.get("name") or "") == primary_name:
                primary = gpu
                break
    if primary is None and gpus:
        primary = max(
            gpus,
            key=lambda g: (
                g.get("vendor") == "nvidia",
                float(g.get("vram_free_gb") or 0),
                float(g.get("vram_total_gb") or 0),
            ),
        )
    if primary is None and primary_name:
        primary = {
            "name": primary_name,
            "vendor": acc.get("vendor"),
            "vram_total_gb": acc.get("vram_total_gb"),
            "vram_free_gb": acc.get("vram_free_gb"),
            "integrated": False,
        }

    platform_name = str(hw.get("os") or "Unknown")
    if primary is not None:
        ident = primary.get("gpu_catalog") if isinstance(primary.get("gpu_catalog"), dict) else None
        prim_vram = primary.get("vram_total_gb")
        acc_vram = acc.get("vram_total_gb")
        vram_for_ident = (
            float(prim_vram) if prim_vram is not None else (float(acc_vram) if acc_vram is not None else None)
        )
        if not ident:
            ident = identify_gpu(
                str(primary.get("name") or ""),
                str(primary.get("vendor") or acc.get("vendor") or "") or None,
                vram_total_gb=vram_for_ident,
                integrated=primary.get("integrated"),
                unified_memory=primary.get("unified_memory"),
                platform_name=platform_name,
            )
    else:
        ident = {
            "matched": False,
            "fallback": True,
            "id": "cpu-only",
            "vendor": "other",
            "name": "未检测到独立 GPU",
            "model_name": "未检测到独立 GPU",
            "architecture": "CPU",
            "backend": "cpu",
            "type": "cpu",
            "typical_vram_gb": None,
            "vram_variants_gb": [],
            "notes": "未检测到可用 GPU，全部按 CPU 兜底规划",
            "match_quality": "fallback",
            "matched_pattern": "",
            "input_name": "",
        }

    vram_total = float(primary.get("vram_total_gb") or 0.0) if primary else 0.0
    vram_free_raw = primary.get("vram_free_gb") if primary else None
    vram_free = float(vram_free_raw) if vram_free_raw is not None else None
    ram_total = float(memory.get("total_gb") or hw.get("ram_total_gb") or 0.0)
    ram_available = float(memory.get("available_gb") or 0.0)
    disk_free_raw = data_disk.get("free_gb")
    disk_free = float(disk_free_raw) if disk_free_raw is not None else None
    disk_is_nvme = bool(
        data_disk.get("is_nvme")
        or "nvme" in str(data_disk.get("name") or "").lower()
        or "nvme" in str(data_disk.get("device") or "").lower()
        or "nvme" in str(data_disk.get("model") or "").lower()
    )
    gpu_type = str(ident.get("type") or "desktop")
    integrated = bool(
        primary and (primary.get("integrated") or primary.get("unified_memory") or gpu_type == "integrated")
    )
    unified = bool(
        primary and (primary.get("unified_memory") or gpu_type == "unified" or str(ident.get("vendor")) == "apple")
    )
    integrated = integrated and not unified
    has_gpu = bool(primary is not None and (vram_total > 0 or unified or integrated))
    cpu_only = not has_gpu
    if cpu_only and (integrated or unified):
        cpu_only = False
    return {
        "primary": primary or {},
        "ident": ident,
        "vram_total": vram_total,
        "vram_free": vram_free,
        "ram_total": ram_total,
        "ram_available": ram_available,
        "disk_free": disk_free,
        "disk_is_nvme": disk_is_nvme,
        "disk": data_disk,
        "cpu_model": str(cpu.get("model") or cpu.get("name") or "未知处理器"),
        "cpu_physical": int(cpu.get("physical_cores") or 0),
        "cpu_logical": int(cpu.get("logical_cores") or 0),
        "platform": platform_name,
        "integrated": integrated,
        "unified": unified,
        "cpu_only": cpu_only,
        "gpus": gpus,
        "has_igpu": any(
            bool(g.get("integrated")) or str((g.get("gpu_catalog") or {}).get("type") or "") == "integrated"
            for g in gpus
        ),
        "multi_gpu": hw.get("multi_gpu") or acc.get("multi_gpu") or {},
        "has_cuda": bool(
            acc.get("has_cuda")
            or (
                str(acc.get("backend") or "").lower() == "cuda"
                and str((primary or {}).get("vendor") or ident.get("vendor") or "").lower() == "nvidia"
            )
        ),
        "nvidia_driver_broken": bool(acc.get("nvidia_driver_broken")),
    }


def _tier_label(
    *,
    profile_id: str,
    band: str,
    backend_label: str,
    unified: bool,
    ram_total: float,
    pool: float,
    vram_total: float,
    integrated: bool,
    cpu_only: bool,
) -> str:
    if cpu_only:
        return "纯 CPU 档（无独立显卡）"
    if unified:
        return f"Apple 统一内存 · {ram_total:.0f}GB（约 {pool:.0f}GB 可用）"
    if integrated:
        return "核显 / 共享内存档（CPU 兜底）"
    if profile_id == "amd-rocm":
        suffix = " · Windows 需降级" if backend_label.startswith("ROCm（Windows") else ""
        return f"AMD ROCm 档 · {vram_total:g}GB 显存{suffix}"
    if profile_id == "intel-arc":
        return f"Intel Arc 档 · {vram_total:g}GB 显存（需配置加速后端）"
    if profile_id == "unknown-gpu":
        return f"未知 GPU · {vram_total:g}GB 显存（按显存安全回退）"
    return f"{BAND_LABELS.get(band, band)} · {backend_label}"


def build_personal_recommendation(
    hardware: dict[str, Any],
    *,
    catalog_path: Any = None,
) -> dict[str, Any]:
    """Build the hardware-driven personalized recommendation payload."""

    ctx = _normalize_hardware(hardware)
    primary = ctx["primary"]
    ident = ctx["ident"]
    vram_total = float(ctx["vram_total"])
    vram_free = ctx["vram_free"]
    ram_total = float(ctx["ram_total"])
    ram_available = float(ctx["ram_available"])
    disk_free = ctx["disk_free"]
    integrated = bool(ctx["integrated"])
    unified = bool(ctx["unified"])
    cpu_only = bool(ctx["cpu_only"])
    platform_name = str(ctx["platform"])
    platform_low = platform_name.lower()

    raw_name = str(primary.get("name") or ident.get("input_name") or ident.get("name") or "未检测到独立 GPU")
    vendor = str(ident.get("vendor") or primary.get("vendor") or "other").lower()
    catalog_backend = str(ident.get("backend") or "cpu").lower()
    unknown_gpu = bool(not ident.get("matched")) and not cpu_only

    band, pool = _capacity_band(vram_total, ram_total, integrated=integrated, unified=unified, cpu_only=cpu_only)
    if band == "igpu" and integrated:
        band = "igpu"

    # Active backend / execution feasibility.
    if cpu_only:
        profile_id = "cpu-only"
        backend = "cpu"
        backend_label = "CPU 兜底"
        active_backend = "cpu"
    elif unified:
        profile_id = "apple-unified"
        backend = "mps"
        backend_label = "MPS（Metal 统一内存）"
        active_backend = "mps"
    elif integrated:
        profile_id = "integrated"
        backend = "cpu"
        backend_label = "CPU 兜底（核显共享内存）"
        active_backend = "cpu"
    elif vendor == "nvidia" and ctx["has_cuda"] and not ctx["nvidia_driver_broken"]:
        profile_id = band
        backend = "cuda"
        backend_label = "CUDA"
        active_backend = "cuda"
    elif vendor == "nvidia" and ctx["nvidia_driver_broken"]:
        profile_id = "unknown-gpu" if unknown_gpu else band
        backend = "cuda"
        backend_label = "CUDA 不可用（驱动异常，CPU 兜底）"
        active_backend = "cpu"
    elif vendor == "amd":
        profile_id = "amd-rocm"
        backend = "rocm"
        if "win" in platform_low:
            backend_label = "ROCm（Windows 需降级/CPU 兜底）"
            active_backend = "cpu"
        else:
            backend_label = "ROCm"
            active_backend = "rocm"
    elif vendor == "intel":
        profile_id = "intel-arc"
        backend = "vulkan"
        backend_label = "Vulkan / oneAPI（需配置，当前多为 CPU 兜底）"
        active_backend = "cpu"
    else:
        profile_id = "unknown-gpu" if unknown_gpu else "cpu-only"
        backend = catalog_backend if catalog_backend != "cpu" else "cpu"
        backend_label = "CPU 兜底（未知显卡）"
        active_backend = "cpu"
    if unknown_gpu and vendor == "nvidia" and active_backend == "cuda":
        profile_id = "unknown-gpu"

    # Scenario templates.
    if cpu_only or integrated:
        template = _fallback_profile(integrated=integrated, ram_total=ram_total)
    else:
        template = _band_profiles().get(band, _band_profiles()["8gb"])
        template = {key: dict(value) for key, value in template.items()}

    # Context-specific adjustments.
    has_cuda_backend = active_backend == "cuda"
    h3_8gb_32 = supports_8gb_h3_nvfp4(has_cuda=has_cuda_backend, vram_total_gb=vram_total, ram_total_gb=ram_total)
    h3_8gb_low_ram = is_8gb_class_cuda(has_cuda=has_cuda_backend, vram_total_gb=vram_total) and not h3_8gb_32
    if profile_id == "8gb" and h3_8gb_32:
        template["video"] = _r(
            "degrade",
            H3_NVFP4_DISPLAY_NAME,
            H3_NVFP4_QUANT,
            None,
            "系统内存流式（tela --vram-budget 8gb --spark on）；页面文件保持开启",
            False,
            SINGLE,
            "系统内存流式、实测零写盘：960×544 / 107 帧 / 4 步 / CFG1.0 / er_sde，"
            "单镜约 67.4–83.8 秒；页面文件保持开启",
            "LTX-Video 2B（更省内存的草稿方案）；Wan 2.2 TI2V 5B（需更多显存）",
        )
    elif profile_id == "8gb" and h3_8gb_low_ram:
        ram_txt = f"{ram_total:.1f}GB" if ram_total else "不足 32GB"
        template["video"] = _r(
            "degrade",
            "LTX-Video 2B",
            "fp8",
            None,
            "VAE 解码阶段 CPU offload（约 1GB）",
            False,
            SINGLE,
            f"768×512、≤121 帧短片；本机内存 {ram_txt}：MiniMax H3 NVFP4 + tela 在 16GB 内存下每镜约 6GB 写盘"
            "（8GB 显存 + 32GB 内存实测零写盘、单镜约 67–84 秒），故默认退回 LTX；升级到 32GB 内存后可改选 H3",
            "MiniMax H3 Ref2VA 33B NVFP4（需 32GB 内存才实测零写盘；内存不足时每镜约 6GB 写盘）",
        )
    if profile_id == "apple-unified":
        for key, row in template.items():
            if key == "text" and row["status"] == "run":
                row["offload"] = "不需要独立 offload（统一内存池；GPU 与系统共享）"
                row["note"] = (
                    f"{row['note']}；Apple 统一内存按总内存约 70% 估算可用 {pool:.0f}GB，"
                    "GPU 满载时系统和其他 App 会变慢"
                )
            elif key in {"image", "video", "upscale", "3d"}:
                if row["status"] == "run":
                    row["status"] = "degrade"
                row["note"] = (
                    "统一内存可用约 "
                    f"{pool:.0f}GB，可尝试 MPS 路径但依赖工具链支持（ComfyUI/SeedVR2/TRELLIS 的 MPS 轮子"
                    "需自行验证），速度/稳定性不如同显存 CUDA；" + row["note"]
                )
            elif key == "audio" and row["status"] == "run":
                row["note"] = "Apple Silicon 建议优先用 CPU/CoreML 语音链路；MPS 加速取决于工具链支持；" + row["note"]
    if profile_id == "amd-rocm":
        for key, row in template.items():
            if active_backend == "rocm":
                if row["status"] == "run":
                    row["note"] = "ROCm 可加速；请确认 PyTorch/ComfyUI 使用 ROCm 轮子。" + row["note"]
            elif row["status"] in {"run", "degrade"}:
                row["status"] = "degrade" if key in {"image", "video", "upscale", "3d"} else "degrade"
                row["note"] = (
                    "Windows 下无 ROCm 一键链路：需自行配置 ROCm/Vulkan，或先用 CPU 兜底（较慢）。" + row["note"]
                )
    if profile_id == "intel-arc":
        for _key, row in template.items():
            if row["status"] == "run":
                row["status"] = "degrade"
            row["note"] = (
                "Intel Arc 当前一键部署仍以 CUDA 为主，需自行配置 Vulkan/oneAPI（或 CPU 兜底）。" + row["note"]
            )
    if profile_id == "unknown-gpu" or unknown_gpu:
        for key, row in template.items():
            if key in {"video", "upscale", "3d", "image"} and row["status"] == "run":
                row["status"] = "degrade"
                row["note"] = "GPU 型号未收录，按实际显存安全回退并预留余量；先按降级配置试跑。" + row["note"]

    # Free VRAM pressure: keep the plan but surface the current limit clearly.
    low_free_vram = bool(vram_total > 0 and vram_free is not None and vram_free < max(2.0, vram_total * 0.45))
    if low_free_vram and profile_id in {"8gb", "12gb", "16gb", "24gb"}:
        # Tight cards should not start with heavy multi-task load.
        for key in {"image", "video", "3d"}:
            heavy_row = template.get(key)
            if heavy_row and heavy_row["status"] == "run" and vram_free is not None and vram_free < vram_total * 0.35:
                heavy_row["status"] = "degrade"
                heavy_row["note"] = (
                    f"当前空闲显存仅 {vram_free:.1f}GB（共 {vram_total:g}GB），先关闭占显存程序再跑；"
                    + heavy_row["note"]
                )

    # Low RAM safety.
    low_ram = bool(ram_total and ram_total < 8)
    for key, row in template.items():
        if row["status"] == "run" and low_ram and key in {"image", "video", "upscale", "3d"}:
            row["status"] = "degrade"
            row["note"] = "系统内存不足 8GB，加载/后处理容易吃紧；" + row["note"]

    # SSD streaming availability.
    disk_known = disk_free is not None and disk_free > 0
    for _key, row in template.items():
        if row["ssd_stream"] and (not disk_known or float(disk_free or 0) < 60.0):
            row["ssd_stream"] = False
            row["ssd_note"] = "当前可用磁盘不足 60GB，SSD 流式不可用"
            row["note"] = "可用磁盘不足 60GB，SSD 流式不可用，需清理磁盘或改用全显存方案；" + row["note"]

    scenarios: list[dict[str, Any]] = []
    for sid, sname in SCENARIO_ORDER:
        row = template[sid]
        scenarios.append(
            {
                "id": sid,
                "name": sname,
                "status": row["status"],
                "status_label": STATUS_LABELS.get(row["status"], row["status"]),
                "tone": STATUS_TONES.get(row["status"], "gray"),
                "model": row["model"],
                "quant": row["quant"],
                "context": row["context"],
                "offload": row["offload"],
                "ssd_stream": bool(row["ssd_stream"]),
                "ssd_stream_label": row["ssd_note"],
                "concurrency": row["concurrency"],
                "note": row["note"],
                "alternative": row["alternative"],
            }
        )

    by_id = {s["id"]: s for s in scenarios}
    text = by_id["text"]

    # Detected summary line.
    if unified:
        vram_desc = f"统一内存 {ram_total:.0f} GB（约 {pool:.0f} GB 可用）"
    elif integrated:
        vram_desc = "核显（共享内存，不计独立显存）"
    elif cpu_only:
        vram_desc = "无独立显卡"
    else:
        free_txt = f"，空闲 {vram_free:.1f} GB" if vram_free is not None else ""
        vram_desc = f"{format_vram(vram_total)} 显存{free_txt}"
    detected_line = f"检测到：{raw_name} · {vram_desc} · {ram_total:.1f} GB 内存 · {ctx['cpu_model']} · {backend_label}"

    tier_label = _tier_label(
        profile_id=profile_id,
        band=band,
        backend_label=backend_label,
        unified=unified,
        ram_total=ram_total,
        pool=pool,
        vram_total=vram_total,
        integrated=integrated,
        cpu_only=cpu_only,
    )

    # Score: capacity base + RAM/CPU/disk/backend modifiers.
    score = BAND_SCORES.get(band, 30)
    if ram_total >= 32:
        score += 5
    elif ram_total >= 16:
        score += 2
    elif ram_total and ram_total < 8:
        score -= 6
    if ctx["cpu_logical"] >= 16:
        score += 3
    elif ctx["cpu_logical"] >= 8:
        score += 1
    elif ctx["cpu_logical"] and ctx["cpu_logical"] < 4:
        score -= 2
    if disk_known:
        if float(disk_free or 0) >= 200:
            score += 2
        elif float(disk_free or 0) < 40:
            score -= 5
        elif float(disk_free or 0) < 80:
            score -= 1
    if profile_id == "amd-rocm" and active_backend == "cpu":
        score -= 8
    elif profile_id == "intel-arc":
        score -= 10
    elif profile_id == "integrated" or low_free_vram:
        score -= 4
    if int(ctx["multi_gpu"].get("count") or 0) > 1:
        score += 2
    score = max(0, min(100, int(round(score))))

    # Primary recommendation = text model (most universal), with clear config.
    context_txt = f" · {text['context']:,} 上下文".replace(",", "") if text["context"] else ""
    primary_ctx = f"· {text['context']} 上下文" if text["context"] else ""
    primary_rec = {
        "title": f"首选：{text['model']} · {text['quant']}{context_txt}",
        "summary": (
            f"{text['model']}（{text['quant']}）{primary_ctx}；"
            f"{text['offload']}；{text['ssd_stream_label']}；{text['concurrency']}"
        ),
        "model": text["model"],
        "quant": text["quant"],
        "context": text["context"],
        "offload": text["offload"],
        "ssd_stream": bool(text["ssd_stream"]),
        "reason": text["note"],
        "status": text["status"],
        "status_label": text["status_label"],
    }

    # Limitations / reasons.
    limits: list[str] = []
    if cpu_only:
        limits.append("未检测到可用独立显卡：只建议轻量文本/语音，图像、视频、3D 不建议在本机跑")
    elif integrated:
        limits.append("核显共享系统内存、没有独立显存：规划按 CPU 兜底，不要当作独显来配置大模型")
    elif unified:
        limits.append(
            f"Apple 统一内存与系统共用：按总内存约 70% 估算可用 {pool:.0f}GB，GPU 满载时系统会变慢，不按独立显存处理"
        )
    elif vram_total <= 6:
        limits.append(f"显存仅 {vram_total:g}GB：仅建议 4B 级文本模型；图像/视频/3D 多数需要降级或跳过")
    elif vram_total <= 8:
        if profile_id == "8gb" and h3_8gb_32:
            limits.append(
                "8GB 显存 + 32GB 内存：视频首选 MiniMax H3 Ref2VA 33B NVFP4 + turbo LoRA + tela，"
                "系统内存流式实测零写盘；960×544 / 107 帧 / 4 步单镜约 67–84 秒；页面文件保持开启；"
                "仍按降级档使用，生成前关闭占显存程序"
            )
        elif profile_id == "8gb" and h3_8gb_low_ram:
            limits.append(
                f"8GB 显存但系统内存仅 {ram_total:.1f}GB：视频默认退回 LTX-Video 2B；"
                "MiniMax H3 在 16GB 内存下每镜约 6GB 写盘，升级到 32GB 内存后可零写盘（实测 67–84 秒/镜）"
            )
        else:
            limits.append("8GB 显存：文本 9B / SDXL 可跑，但视频、3D、SeedVR2 超分需降级；不要同时开多个生成任务")
    elif vram_total <= 16:
        limits.append(
            "12–16GB 显存：能覆盖主流图像和轻量视频；MiniMax H3 33B 建议 NVFP4 + turbo LoRA + tela 配方"
            "（最低 8GB 显存 + 32GB 内存实测零写盘），16GB 显存放宽批处理并留余量"
        )
    elif vram_total <= 24:
        limits.append(
            "24GB 显存：主流图像/视频全显存；MiniMax H3 33B 建议 NVFP4 + turbo LoRA + tela 配方"
            "（主模型约 11.95GB，32GB 内存实测零写盘），无需沿用旧 INT8 的 SSD 流式方案"
        )
    elif vram_total <= 32:
        limits.append(
            "32GB 显存：大部分工作负载全显存；MiniMax H3 33B 用 NVFP4 + turbo LoRA + tela 更轻"
            "（32GB 内存实测零写盘），仍标为降级尝鲜但不再要求 SSD 流式"
        )
    elif vram_total <= 64:
        limits.append("48–64GB 工作站显存：目录内全部场景可全显存驻留、无需 offload；同时跑多任务仍要留显存给系统/显示")
    else:
        limits.append("80GB+ 旗舰/服务器显存：全显存高并发；本应用默认按主卡规划，多卡张量并行需额外配置")

    if low_free_vram and vram_free is not None:
        used = max(0.0, vram_total - vram_free)
        limits.append(
            f"当前显存偏紧：空闲 {vram_free:.1f}GB / 共 {vram_total:g}GB（已占用约 {used:.1f}GB），"
            "生成前请关闭游戏、浏览器 GPU 加速或其他占显存程序"
        )
    if ram_total and ram_total < 16 and not (cpu_only or integrated):
        limits.append(f"系统内存 {ram_total:.1f}GB 偏小：CPU offload / 大模型加载会吃紧，建议关闭后台程序或升级到 32GB")
    elif ram_total and ram_total < 8:
        limits.append(f"系统内存 {ram_total:.1f}GB 过小：仅建议轻量文本，图像/视频/3D 容易失败")
    if disk_known and float(disk_free or 0) < 40:
        limits.append(f"可用磁盘仅 {float(disk_free or 0):.1f}GB：不足以放下 20GB+ 大模型，也不支持 SSD 流式")
    elif disk_known and float(disk_free or 0) < 80 and not (cpu_only or integrated):
        limits.append(f"可用磁盘 {float(disk_free or 0):.1f}GB：可装中小模型，大型 20GB+ 模型需先清理磁盘")
    if ctx["disk_is_nvme"]:
        limits.append("数据盘识别为 NVMe：SSD 流式与大模型加载速度更佳")
    elif not (cpu_only or integrated) and disk_known and not ctx["disk_is_nvme"]:
        limits.append("未确认数据盘为 NVMe：大模型加载/SSD 流式可能偏慢，建议把模型放在 NVMe SSD")

    multi = ctx["multi_gpu"] if isinstance(ctx["multi_gpu"], dict) else {}
    gpu_count = int(multi.get("count") or len(ctx["gpus"]) or (0 if cpu_only else 1))
    if gpu_count > 1:
        limits.append(
            f"检测到 {gpu_count} 张显卡：规划按主卡 {primary.get('name')}（{format_vram(vram_total)}）计算，"
            "默认不合并显存；张量并行/多卡分层需要手动配置"
        )
    if ctx["has_igpu"] and not integrated and not cpu_only:
        limits.append("检测到核显 + 独显：核显不参与 AI 规划，也不会把它的共享内存并进显存")
    if profile_id == "amd-rocm":
        if active_backend == "rocm":
            limits.append("AMD ROCm：需确认系统为 Linux 且 PyTorch/ComfyUI 使用 ROCm 轮子；本应用一键部署主要面向 CUDA")
        else:
            limits.append(
                "AMD 显卡在 Windows 下没有 ROCm 一键链路：默认降级/CPU 兜底；"
                "可手动配置 Vulkan/ROCm（Linux）或改用 NVIDIA 设备"
            )
    elif profile_id == "intel-arc":
        limits.append("Intel Arc：当前一键部署以 CUDA 为主，需自行配置 Vulkan/oneAPI，否则按 CPU 兜底（较慢）")
    if unknown_gpu:
        limits.append(
            f"GPU 型号未收录（{raw_name}）：按 {vendor_label(vendor)} + 实际 {format_vram(vram_total)} 做保守回退；"
            "可更新 gpu_catalog.json 获得更精细建议"
        )
    if ctx["nvidia_driver_broken"]:
        limits.append("检测到 NVIDIA 显卡但 nvidia-smi 不可用：请更新 NVIDIA 驱动后重新检测，当前先按 CPU 兜底")
    if cpu_only and ram_total >= 16:
        limits.append("纯 CPU 模式：内存虽可装下更大模型，但出字速度慢，建议控制在 9B 以内并缩短上下文")

    # Alternatives: primary alternatives + scenario-specific standouts.
    alternatives: list[dict[str, str]] = []
    if text.get("alternative"):
        alternatives.append({"title": "文本替代", "detail": text["alternative"]})
    for sid, sname in SCENARIO_ORDER[1:]:
        row = by_id[sid]
        if row["status"] in {"run", "degrade"} and row["alternative"]:
            alternatives.append({"title": f"{sname}替代", "detail": row["alternative"]})

    # Human summary for simple mode.
    non_text_bits = []
    for sid, sname in SCENARIO_ORDER[1:]:
        row = by_id[sid]
        short = sname.split(" ")[0].split("（")[0]
        non_text_bits.append(f"{short}{row['status_label']}")
    if profile_id in {"48gb", "96gb"}:
        other_summary = "图像、视频、语音、超分、3D 均可全显存直接跑，无需 offload/SSD 流式。"
    elif profile_id in {"igpu", "cpu-only", "integrated"}:
        other_summary = "图像、视频、3D 不建议在本机跑；语音/超分仅作 CPU 兜底。"
    else:
        other_summary = "；".join(non_text_bits) + "。"
    simple_summary = (
        f"你的电脑是 {raw_name}（{vram_desc}）+ {ram_total:.1f} GB 内存，属于「{tier_label}」。"
        f"{primary_rec['title']}；{other_summary}"
    )

    legacy_tier = LEGACY_TIER.get(band, "balanced")
    if cpu_only or integrated:
        legacy_tier = "easy"
    headline = f"{raw_name} · {vram_desc} · {backend_label}：{tier_label}"

    multi_detected = {
        "count": gpu_count,
        "vendors": list(multi.get("vendors") or sorted({str(g.get("vendor") or "") for g in ctx["gpus"]})),
        "total_vram_gb": multi.get(
            "total_vram_gb", round(sum(float(g.get("vram_total_gb") or 0) for g in ctx["gpus"]), 2)
        ),
        "single_gpu_max_vram_gb": multi.get("single_gpu_max_vram_gb", vram_total),
        "layer_split_available": bool(multi.get("layer_split_available")),
        "tensor_parallel_available": bool(multi.get("tensor_parallel_available")),
        "note": (
            f"共 {gpu_count} 张显卡；规划按主卡 {format_vram(vram_total)} 计算，不默认合并显存"
            if gpu_count > 1
            else f"单卡：按 {format_vram(vram_total)} 显存规划"
        ),
    }

    catalog = load_gpu_catalog(catalog_path) if catalog_path is not None else load_gpu_catalog()
    return {
        "schema_version": 1,
        "catalog_updated_at": str(catalog.get("updated_at") or ""),
        "catalog_count": int(catalog.get("gpu_count") or len(catalog.get("gpus") or [])),
        "tier": {
            "id": profile_id,
            "band": band,
            "label": tier_label,
            "legacy_tier": legacy_tier,
            "score": score,
            "score_label": f"硬件适配分 {score}/100",
        },
        "score": score,
        "headline": headline,
        "simple_summary": simple_summary,
        "detected_line": detected_line,
        "detected": {
            "gpu_name": raw_name,
            "gpu_model": ident.get("model_name"),
            "gpu_id": ident.get("id"),
            "vendor": vendor,
            "vendor_label": vendor_label(vendor),
            "architecture": ident.get("architecture"),
            "gpu_type": ident.get("type"),
            "backend": backend,
            "backend_label": backend_label,
            "active_backend": active_backend,
            "catalog_backend": catalog_backend,
            "vram_total_gb": round(vram_total, 2) if vram_total else None,
            "vram_free_gb": round(float(vram_free), 2) if vram_free is not None else None,
            "vram_typical_gb": ident.get("typical_vram_gb"),
            "vram_variants_gb": ident.get("vram_variants_gb") or [],
            "unified_pool_gb": round(pool, 2) if unified else None,
            "ram_total_gb": round(ram_total, 2),
            "ram_available_gb": round(ram_available, 2),
            "cpu_model": ctx["cpu_model"],
            "cpu_physical_cores": ctx["cpu_physical"],
            "cpu_logical_cores": ctx["cpu_logical"],
            "disk_free_gb": round(float(disk_free), 2) if disk_free is not None else None,
            "disk_mount": str(ctx["disk"].get("mount") or ""),
            "disk_is_nvme": bool(ctx["disk_is_nvme"]),
            "os": platform_name,
            "os_version": str(hardware.get("os_version") or ""),
            "gpu_count": gpu_count,
            "has_dgpu": bool(not integrated and not cpu_only and not unified),
            "has_igpu": bool(ctx["has_igpu"]),
            "integrated": integrated,
            "unified_memory": unified,
            "unknown_gpu": unknown_gpu,
            "multi_gpu": multi_detected,
            "summary": detected_line,
            "catalog_notes": ident.get("notes"),
            "match_quality": ident.get("match_quality"),
        },
        "vram_effective_gb": round(pool, 2),
        "primary": primary_rec,
        "scenarios": scenarios,
        "limits": limits,
        "alternatives": alternatives,
        "multi_gpu_note": multi_detected["note"],
        "legacy_tier": legacy_tier,
        "total_cycles": 6,
    }


def attach_personalized(hardware: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``hardware`` with a ``personalized`` recommendation."""

    out = dict(hardware)
    out["personalized"] = build_personal_recommendation(hardware)
    return out


def onboarding_tier_from_advice(advice: dict[str, Any]) -> dict[str, str]:
    """Map the personalized result to the onboarding 5-tier vocabulary."""

    band = str((advice.get("tier") or {}).get("band") or "8gb")
    tier_id = str((advice.get("tier") or {}).get("id") or "")
    legacy = str(advice.get("legacy_tier") or "balanced")
    if tier_id in {"cpu-only", "integrated"} or band in {"igpu", "4gb", "6gb"}:
        tid, name = "light", "轻量省资源"
    elif band in {"24gb", "32gb", "48gb", "96gb"}:
        tid, name = "max", "极致榨干"
    elif band in {"16gb"} or legacy == "hard":
        tid, name = "high", "高性能"
    elif band in {"8gb", "12gb"} or legacy == "balanced":
        tid, name = "balanced", "均衡推荐"
    else:
        tid, name = "light", "轻量省资源"
    reason = (
        f"检测到 {advice.get('detected_line', '').replace('检测到：', '')}；"
        f"属于「{(advice.get('tier') or {}).get('label', '')}」，首选 {advice.get('primary', {}).get('title', '')}"
    )
    return {"id": tid, "name": name, "reason": reason}
