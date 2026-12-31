from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "src/local_ai_hub/data/model_catalog.json"
LIFE = ROOT / "src/local_ai_hub/lifecycle/data/model_catalog.json"
OUT = ROOT / "src/local_ai_hub/data/model_profiles.json"
UPDATED = "2026-12-30"

CATEGORY_TIPS = {
    "text": {
        "strengths": ["本地对话/推理/代码辅助", "低延迟常驻，可作为本地 Agent 与工具调用后端"],
        "scenarios": ["写作与润色", "代码与脚本生成", "提示词扩写", "离线知识问答"],
        "output": "文本 / Markdown / 结构化 JSON",
        "weaknesses": ["长上下文会放大显存/内存占用", "复杂多模态需按具体量化与运行时确认"],
        "tasks": ["文本生成", "编程助手", "提示词与分镜文本", "本地 Agent"],
        "tips": ["优先设置 8K–16K 上下文控制 KV 占用", "按显存选择 Q4/Q3 量化，显存不足时启用 Ollama 内存卸载"],
    },
    "image": {
        "strengths": ["文生图/图生图与首帧资产", "可固定 seed、分辨率与风格参数复现"],
        "scenarios": ["角色与场景资产图", "分镜首帧", "海报/封面", "局部重绘与编辑"],
        "output": "PNG/JPEG，常见 512–1536 边长",
        "weaknesses": ["高分辨率与多图批处理显存增长明显", "细节与文字能力随模型差异大"],
        "tasks": ["文生图", "图生图", "首帧出图", "资产一致性"],
        "tips": ["先以 768–1024 边长、20–30 步验证效果", "固定 seed 与风格词后再放大"],
    },
    "video": {
        "strengths": ["图生视频/参考生视频，支持镜头运动与分镜延展"],
        "scenarios": ["AI 漫剧分镜出片", "图生视频", "参考图视频", "草稿预演"],
        "output": "MP4/WebM，常见 480p–768p、4–10 秒/镜",
        "weaknesses": ["帧数/分辨率提高会显著增加显存与时间", "低显存需内存卸载或磁盘流式"],
        "tasks": ["图生视频", "参考生视频", "分镜动画", "白模预演"],
        "tips": ["低显存优先 4 步 turbo LoRA + CFG 1.0", "长镜头分段生成，保持页面文件开启"],
    },
    "upscale": {
        "strengths": ["视频/图像超分放大与细节修复", "可逐帧批量处理"],
        "scenarios": ["成片 1080p 放大", "重点镜头画质修复", "普通镜头批量超分"],
        "output": "2x/4x 图像或视频帧序列",
        "weaknesses": ["逐帧处理耗时随分辨率与帧数上升", "过高放大倍数可能放大噪点"],
        "tasks": ["视频超分", "图像放大", "画质修复"],
        "tips": ["普通镜用轻量模型，重点镜再用高质模型", "按帧数估算时间并分批处理"],
    },
    "audio": {
        "strengths": ["本地语音识别/合成，离线运行"],
        "scenarios": ["配音合成", "旁白生成", "字幕转写", "对白校对"],
        "output": "WAV/MP3 音频或时间戳文本",
        "weaknesses": ["音色克隆与情感控制需参考音频质量", "长音频需分段合成"],
        "tasks": ["文本转语音", "语音转字幕", "配音", "旁白"],
        "tips": ["配音输出后统一转 192kbps MP3", "长文本按句分段并保留时间戳"],
    },
    "3d": {
        "strengths": ["单图生成可编辑 3D 网格与贴图", "可导出 GLB 进入 Blender 后处理"],
        "scenarios": ["角色/道具白模", "3D 资产预演", "玩具与建筑构件", "纹理烘焙"],
        "output": "GLB/OBJ 网格，含可选 PBR 贴图",
        "weaknesses": ["高分辨率/高面数工作流可能写盘或超时", "复杂背面与细长结构可能出现伪影"],
        "tasks": ["图生 3D", "白模预演", "道具建模", "GLB 导出"],
        "tips": ["低显存使用 1024/512 安全预设", "先出白模验证轮廓，再做贴图精修"],
    },
}

CURATED: dict[str, dict[str, Any]] = {
    "minimax-h3-ref2va-local": {
        "family": "minimax-h3",
        "generation_characteristics": {
            "strengths": [
                "33B 视频旗舰，参考图一致性、运动和原生音频兼顾",
                "NVFP4 + turbo LoRA + tela 0.6.1 在 8GB 显存可跑出高保真漫剧镜头",
            ],
            "suitable_scenarios": [
                "AI 漫剧主线出片",
                "角色参考图生视频",
                "带对白/环境音的视频镜头",
                "需要一致性的多镜头续写",
            ],
            "output_profile": {
                "resolutions": ["960×544", "864×480"],
                "fps": 24,
                "duration": "约 4–6 秒/镜（107 帧，17k+5 对齐）",
                "aspect_ratios": ["16:9"],
                "multimodal": ["text", "image", "reference", "audio"],
            },
            "text_consistency": "参考图角色/场景一致性较强，复杂文字渲染弱，文字应后期叠加",
            "motion": "Ref2VA 参考驱动运动，支持原生音频；高动态场景建议降低单镜动作幅度",
            "weaknesses": [
                "4/6GB 显存低于最低要求不推荐",
                "16GB 内存每镜约 6GB 写盘（spill），需高速 SSD 与页面文件",
                "许可证地区限制需自查",
            ],
            "recommended_tasks": ["漫剧主线视频", "参考图生视频", "首帧转视频", "原生带音频片段"],
            "prompt_tips": [
                "960×544 / 107 帧 / 4 步 / CFG 1.0 / er_sde",
                "turbo LoRA 使用 :1:branch 强度 1.0",
                "tela 0.6.1 建议 --vram-budget 8gb --spark on；页面文件保持开启",
                "cfg=1.0 时负向提示词无效，排除项写成正向句",
            ],
            "highlight": "8GB 显存 + 32GB 内存实测零写盘 67.4–83.8s/镜；16GB 内存每镜约 6GB 写盘",
        },
        "recipes": [
            {
                "id": "h3-nvfp4-tela-8gb",
                "label": "H3 NVFP4 + turbo LoRA :1:branch + tela 0.6.1（主线）",
                "quant": "NVFP4 11.95GB + LoRA 1.82GB + Qwen3-VL 32B NVFP4 14.61GB + 视频/音频 VAE",
                "total_gb": 31.6,
                "runtime": "tela 0.6.1 / ComfyUI",
                "parameters": {
                    "resolution": "960x544",
                    "frames": 107,
                    "steps": 4,
                    "cfg": 1.0,
                    "sampler": "er_sde",
                    "lora": "ref2v_turbo_4step:1:branch",
                    "tela": "--vram-budget 8gb --spark on",
                },
                "requires_cuda": True,
                "supports_ram_offload": True,
                "supports_disk_streaming": True,
                "requires_pagefile_gb": 6.0,
            },
            {
                "id": "h3-int8-old",
                "label": "H3 旧 INT8 + LoRA（不排前，仅兼容回退）",
                "quant": "INT8 19.53GB + LoRA",
                "total_gb": 37.0,
                "runtime": "tela/ComfyUI",
                "parameters": {"note": "旧方案实测 108.8–144.6s/镜、每镜写盘 10–17GB"},
                "requires_cuda": True,
                "supports_ram_offload": True,
                "supports_disk_streaming": True,
                "requires_pagefile_gb": 17.0,
                "deprecated": True,
            },
        ],
        "resources_override": {
            "supports_offload": True,
            "supports_disk_streaming": True,
            "requires_pagefile_gb": 6.0,
            "backends": ["cuda", "tela"],
        },
        "evidence": [
            {
                "source_type": "local_measurement",
                "source": "ai漫剧产线_环境清单.md",
                "measured_at": "2026-12-28",
                "confidence": "high",
                "hardware": {"gpu": "RTX 5060 Laptop", "vram_gb": 8, "ram_gb": 32, "backend": "cuda", "os": "Windows"},
                "recipe": "h3-nvfp4-tela-8gb",
                "metrics": {
                    "seconds": [67.4, 83.8],
                    "peak_vram_gb": 7.2,
                    "disk_write_gb": 0.0,
                    "spill_gb": 0.0,
                    "resolution": "960x544",
                    "frames": 107,
                    "steps": 4,
                },
                "quality_verdict": "同参数下 NVFP4 最快且保真最好，选为当前主线；旧 INT8 更慢且写盘 10–17GB",
            },
            {
                "source_type": "local_measurement",
                "source": "ai漫剧产线_环境清单.md",
                "measured_at": "2026-12-28",
                "confidence": "high",
                "hardware": {"gpu": "RTX 5060 Laptop", "vram_gb": 8, "ram_gb": 16, "backend": "cuda", "os": "Windows"},
                "recipe": "h3-int8-old",
                "metrics": {"disk_write_gb_per_clip": 6.0, "note": "16GB 内存低比特仍残余约 6GB/镜 spill，无法归零"},
                "quality_verdict": "16GB 内存可运行但每镜约 6GB 写盘，页面文件保持开启",
            },
        ],
        "alternatives": ["ltx-video-2b", "wan2.2-ti2v-5b"],
        "not_recommended_when": [
            "显存 < 8GB（4/6GB 不推荐 H3，改用轻量视频模型）",
            "仅 16GB 内存且无页面文件/低速磁盘时需明确写盘风险",
        ],
    },
    "qwen-image-2.1-int8-local": {
        "family": "qwen-image",
        "generation_characteristics": {
            "strengths": [
                "中文提示词理解与复杂文字渲染显著优于 SDXL",
                "6.76GB 扩散主体配合顺序加载可在 8GB 显存工作",
                "支持图生图与一致性 LoRA",
            ],
            "suitable_scenarios": ["中文漫剧首帧/资产图", "带文字的海报与封面", "角色一致性系列图", "分镜首帧生成"],
            "output_profile": {
                "resolutions": ["768–1024（建议首帧 768）", "可扩展 1024+"],
                "default_steps": 20,
                "default_cfg": 1.0,
                "shift": 3.1,
                "aspect_ratios": ["16:9", "1:1", "3:4", "9:16"],
                "multimodal": ["text", "image"],
            },
            "text_consistency": "文字渲染与中文语义强；角色一致性可叠加 qwen-image-2.1-consistency LoRA",
            "weaknesses": [
                "16.2GB 权重含 9B 文本编码器，低内存/低显存需要阶段卸载",
                "短显存下多图批处理容易 OOM",
                "速度慢于 SDXL",
            ],
            "recommended_tasks": ["文生图首帧", "图生图/编辑", "中文字体海报", "角色一致性出图"],
            "prompt_tips": [
                "首帧分辨率 768、steps 20；蓝图默认 30 步 cfg 1",
                "提示词显式锁定景别、机位与角色特征，避免默认正面全身",
                "可叠加 consistency LoRA 保持多镜一致",
            ],
            "highlight": "本机出图/首帧主模型：6.76GB 扩散 + 8.82GB 文本编码器 + 0.63GB VAE，中文与文字渲染优先",
        },
        "weights_components": [
            {"name": "qwen_image_2.1_int8_convrot.safetensors", "role": "diffusion", "size_gb": 6.76},
            {
                "name": "qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors",
                "role": "text_encoder",
                "size_gb": 8.82,
            },
            {"name": "qwen_image_2.1_vae_bf16.safetensors", "role": "vae", "size_gb": 0.63},
            {"name": "qwen-image-2.1-consistency.safetensors", "role": "lora_optional", "size_gb": 0.15},
        ],
        "resources_override": {
            "supports_offload": True,
            "supports_disk_streaming": True,
            "requires_pagefile_gb": 0.0,
            "backends": ["cuda", "comfyui"],
        },
        "evidence": [
            {
                "source_type": "local_measurement",
                "source": "ai漫剧产线_环境清单.md",
                "measured_at": "2026-12-28",
                "confidence": "high",
                "hardware": {"gpu": "RTX 5060 Laptop", "vram_gb": 8, "ram_gb": 32, "backend": "cuda", "os": "Windows"},
                "recipe": "qwen-image-2.1-int8-comfyui",
                "metrics": {
                    "component_sizes_gb": {"diffusion": 6.76, "text_encoder": 8.82, "vae": 0.63},
                    "default_resolution": 768,
                    "default_steps": 20,
                },
                "quality_verdict": "实际出图/首帧主模型；中文和文字渲染优先，8GB 显存通过顺序加载运行",
            },
        ],
        "alternatives": ["sdxl-base-1.0", "qwen-image-edit-2511-local"],
        "not_recommended_when": [
            "显存 < 8GB（4/6GB 过滤）",
            "显存 < 16GB 且内存 < 30GB 时让位 SDXL，Qwen 作为降级备选",
        ],
    },
    "trellis-2-int8-local": {
        "family": "trellis-2",
        "generation_characteristics": {
            "strengths": [
                "TRELLIS.2 Turbo int8 在 8GB 显存安全预设下 92.6s 完成，峰值显存 7.21GiB，纹理/锁扣/包角/提手结构完整",
                "MIT 许可，支持可编辑网格与 GLB 导出",
            ],
            "suitable_scenarios": ["角色/道具白模", "复杂机械与带纹理道具", "3D 资产预演", "GLB 进 Blender 后处理"],
            "output_profile": {
                "resolutions": ["安全预设 1024/512", "禁跑 1536/4096（会写盘）"],
                "outputs": ["GLB", "可编辑网格", "PBR 贴图"],
                "sample": "14.08MB，174,587 顶点 / 299,850 三角面",
            },
            "geometry_texture": "几何与旧化纹理还原好；相比 Pixal3D/SDForcer 无额外侧面圆环伪影",
            "weaknesses": [
                "官方高分辨率 shape 1536/texture 4096 会写盘并超时，禁止默认",
                "低显存依赖安全预设与串行执行",
            ],
            "recommended_tasks": ["图生 3D", "道具/角色白模", "贴图烘焙", "GLB 导出"],
            "prompt_tips": [
                "默认使用 Turbo int8 安全预设 1024/512/300k/2048/2048、步数 12/4/4/12",
                "需要更精细贴图时先安全预设出白模，再按显存评估是否精修",
            ],
            "highlight": "本机 3D 默认：Turbo int8 92.6s / 峰值显存 7.21GiB / 零模型 spill，综合最优",
        },
        "weights_components": [
            {"name": "trellis_2_int8_convrot.safetensors", "role": "diffusion", "size_gb": 4.89},
            {"name": "trellis_2_shape_vae_bf16.safetensors", "role": "shape_vae", "size_gb": 1.02},
            {"name": "trellis_2_texture_vae_bf16.safetensors", "role": "texture_vae", "size_gb": 0.88},
            {"name": "dino_v3_vit_l.safetensors", "role": "image_encoder", "size_gb": 1.13},
        ],
        "resources_override": {
            "supports_offload": True,
            "supports_disk_streaming": False,
            "requires_pagefile_gb": 0.0,
            "backends": ["cuda", "comfyui"],
        },
        "evidence": [
            {
                "source_type": "local_measurement",
                "source": "3D模型A-B对比报告.html",
                "measured_at": "2026-12-28",
                "confidence": "high",
                "hardware": {"gpu": "RTX 5060 Laptop", "vram_gb": 8, "ram_gb": 32, "backend": "cuda", "os": "Windows"},
                "recipe": "trellis2-turbo-safe-1024",
                "metrics": {
                    "seconds": 92.6,
                    "peak_vram_gb": 7.21,
                    "peak_ram_gb": 22.45,
                    "min_free_ram_gb": 9.27,
                    "disk_write_gb": 0.001,
                    "vertices": 174587,
                    "triangles": 299850,
                },
                "quality_verdict": "综合最优保留默认；比基线 130.1s 快约 40%，无额外侧面圆环伪影",
            },
        ],
        "alternatives": ["triposr", "hunyuan3d-2.1-local"],
        "not_recommended_when": ["禁止默认跑 1536/4096 高分辨率（会写盘/超时）", "显存 < 6GB 或内存 < 12GB 需降级"],
    },
    "sdxl-base-1.0": {
        "family": "sdxl",
        "generation_characteristics": {
            "strengths": ["生态成熟、低门槛稳定出图", "6.94GB 权重适合 6–12GB 显存与低内存机器"],
            "suitable_scenarios": ["英文提示词插画", "通用角色/场景草图", "低配机器图像兜底"],
            "output_profile": {
                "resolutions": ["512–1024"],
                "aspect_ratios": ["1:1", "16:9", "3:4", "9:16"],
                "multimodal": ["text", "image"],
            },
            "text_consistency": "中文提示词与复杂文字弱于 Qwen-Image 2.1",
            "weaknesses": ["文字渲染与中文语义理解一般", "高分辨率细节弱于新模型"],
            "recommended_tasks": ["通用文生图", "低配兜底", "草图/概念图"],
            "prompt_tips": ["使用英文或结构化提示词", "512–768 起步，配合 refiner/放大"],
            "highlight": "6/8/12GB 低内存窗口的稳妥降级方案",
        },
        "evidence": [
            {
                "source_type": "official",
                "source": "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0",
                "measured_at": "2023-07-26",
                "confidence": "high",
                "hardware": {"gpu": "主流 8GB+ 独显", "vram_gb": 8, "ram_gb": 16, "backend": "cuda", "os": "通用"},
                "recipe": "fp16",
                "metrics": {"size_gb": 6.94},
                "quality_verdict": "成熟通用基线；中文和文字渲染不是强项，作为低配降级与备选",
            }
        ],
        "alternatives": ["qwen-image-2.1-int8-local"],
    },
    "ltx-video-2b": {
        "family": "ltx-video",
        "generation_characteristics": {
            "strengths": ["4.2GB 轻量视频模型，6GB+ 显存可运行，速度快", "适合草稿与低配兜底"],
            "suitable_scenarios": ["分镜草稿预演", "低配/无 CUDA 环境兜底", "快速验证运镜"],
            "output_profile": {"resolutions": ["480p–720p"], "multimodal": ["text", "image"], "fps": 24},
            "motion": "轻量快速但复杂动作与角色一致性弱于 H3",
            "weaknesses": ["角色一致性与画面细节弱于 H3", "12GB+ 且 H3 fit 可用时仅作草稿备选"],
            "recommended_tasks": ["草稿视频", "低配视频兜底", "快速预演"],
            "prompt_tips": ["低分辨率快速试镜，确认后再用主线模型精修"],
            "highlight": "轻量草稿备选；H3 可行时不默认退回 LTX",
        },
        "evidence": [
            {
                "source_type": "catalog",
                "source": "src/local_ai_hub/data/model_catalog.json",
                "measured_at": "2026-12-28",
                "confidence": "medium",
                "hardware": {"gpu": "6GB+ 独显", "vram_gb": 6, "ram_gb": 16, "backend": "cuda/vulkan", "os": "通用"},
                "recipe": "fp8",
                "metrics": {"size_gb": 4.2, "min_vram_gb": 6},
                "quality_verdict": "目录质量分 7.4；定位为轻量草稿/低配兜底，非主线旗舰",
            }
        ],
        "alternatives": ["minimax-h3-ref2va-local", "wan2.2-ti2v-5b"],
    },
    "seedvr2-7b-int8-local": {
        "family": "seedvr2",
        "generation_characteristics": {
            "strengths": ["重点镜画质修复与 2x 升 1080p", "本机 INT8 配方已验证"],
            "suitable_scenarios": ["重点镜头超分", "人物面部与细节修复", "成片 1080p 输出"],
            "output_profile": {"scale": "2x", "target": "1920×1080", "mode": "video frames"},
            "weaknesses": ["速度约 4.39s/帧，长视频耗时高", "8GB 显存需串行/卸载"],
            "recommended_tasks": ["重点镜超分", "画质修复"],
            "prompt_tips": ["只对重点镜使用，普通镜走 RelayVSR 节省时间"],
            "highlight": "重点镜 2x 超分，约 4.39s/帧（环境清单口径）",
        },
        "evidence": [
            {
                "source_type": "local_measurement",
                "source": "ai漫剧产线_环境清单.md",
                "measured_at": "2026-12-28",
                "confidence": "medium",
                "hardware": {"gpu": "RTX 5060 Laptop", "vram_gb": 8, "ram_gb": 32, "backend": "cuda", "os": "Windows"},
                "recipe": "seedvr2_7b_int8_convrot x2 quant=int8 batch=9",
                "metrics": {"seconds_per_frame": 4.39, "scale": 2, "target": "1080p"},
                "quality_verdict": "重点镜走 SeedVR2；普通镜走 RelayVSR 0.195s/帧",
            }
        ],
        "alternatives": ["relayvsr-x2-local", "realesrgan-x4plus-local"],
    },
    "relayvsr-x2-local": {
        "family": "relayvsr",
        "generation_characteristics": {
            "strengths": ["普通镜快速 ×2 超分，约 0.195s/帧", "5.2GB 轻量"],
            "suitable_scenarios": ["普通镜头批量超分", "长片批量 1080p"],
            "output_profile": {"scale": "2x", "target": "1920×1080", "mode": "video frames"},
            "weaknesses": ["重点镜细节修复不如 SeedVR2"],
            "recommended_tasks": ["普通镜超分", "批量超分"],
            "prompt_tips": ["普通镜批量用 RelayVSR；重点镜切换 SeedVR2"],
            "highlight": "普通镜 0.195s/帧（环境清单口径）",
        },
        "evidence": [
            {
                "source_type": "local_measurement",
                "source": "ai漫剧产线_环境清单.md",
                "measured_at": "2026-12-28",
                "confidence": "medium",
                "hardware": {"gpu": "RTX 5060 Laptop", "vram_gb": 8, "ram_gb": 32, "backend": "cuda", "os": "Windows"},
                "recipe": "relayvsr_x2_lightx2v_int8_convrot",
                "metrics": {"seconds_per_frame": 0.195, "scale": 2, "target": "1080p"},
                "quality_verdict": "普通镜批量首选",
            }
        ],
        "alternatives": ["seedvr2-7b-int8-local"],
    },
    "qwen3.5-4b": {
        "family": "qwen3.5",
        "generation_characteristics": {
            "strengths": ["2.9GB 轻量，4–6GB 显存即可常驻", "响应快，适合作为低配文本兜底"],
            "suitable_scenarios": ["轻量对话", "提示词润色", "分镜文本", "低配/CPU 兜底"],
            "output_profile": {"context": "建议 8K–32K", "format": "文本/Markdown/JSON"},
            "weaknesses": ["复杂推理与长文质量弱于 9B/27B/35B", "高难代码任务不如大模型"],
            "recommended_tasks": ["轻量文本", "提示词扩写", "低配兜底", "结构化提取"],
            "prompt_tips": ["明确输出格式与步骤，避免超长上下文", "显存 4–6GB 时优先保持全量驻留"],
            "highlight": "4–6GB 显存与低内存机器的轻量首选",
        },
    },
    "qwen3.5-9b": {
        "family": "qwen3.5",
        "generation_characteristics": {
            "strengths": ["8GB 显存均衡主力，5.68GB Q4_K_M 可驻留", "中文、代码、视觉与工具调用较全面"],
            "suitable_scenarios": ["本地 Agent", "漫剧分镜/台词文本", "代码与脚本", "多模态理解"],
            "output_profile": {"context": "本地建议 8K–32K", "format": "文本/Markdown/JSON"},
            "weaknesses": ["长上下文放大 KV 占用", "复杂推理弱于 27B/35B"],
            "recommended_tasks": ["日常文本", "本地 Agent", "视觉理解", "提示词生成"],
            "prompt_tips": ["8GB 显存把上下文控制在 8K–16K", "需要复杂推理时切换至 27B/35B"],
            "highlight": "8GB 显存 + 16/32GB 内存的均衡选择",
        },
    },
    "qwen3.8-27b": {
        "family": "qwen3.8",
        "generation_characteristics": {
            "strengths": ["27B 高质量中文/推理，目录质量分 9.4", "16GB+ 显存可理想驻留，8GB 可内存卸载"],
            "suitable_scenarios": ["复杂剧本/长文推理", "高难代码", "本地 Agent 规划", "16GB+ 显存主力"],
            "output_profile": {"context": "建议 16K–64K（按显存）", "format": "文本/Markdown/JSON"},
            "weaknesses": ["8GB 显存需内存卸载，速度受限", "4/6GB 显存低于最低要求不推荐"],
            "recommended_tasks": ["复杂推理", "长文写作", "代码助手", "Agent 规划"],
            "prompt_tips": ["显存 16GB+ 优先全量驻留", "8GB 显存搭配 32GB 内存使用卸载"],
            "highlight": "16GB 显存档质量的均衡大模型",
        },
    },
    "qwen4-35b-a3b-local": {
        "family": "qwen4",
        "generation_characteristics": {
            "strengths": ["本机 AD-IQ3_S 35B-A3B，质量分 9.6", "MoE 激活参数低，CPU/内存卸载时速度仍可接受"],
            "suitable_scenarios": ["高难推理与漫剧文本", "本地 Agent", "无审查/长文创作", "32GB+ 内存本机模型"],
            "output_profile": {"context": "32GB 内存可到 32K+，小内存降级", "format": "文本/Markdown/JSON"},
            "weaknesses": ["29.8GB 本机权重需要大内存/磁盘空间", "4/6GB 显存低于最低要求；8GB 需流式/卸载"],
            "recommended_tasks": ["高难文本", "本地 Agent", "长文创作", "代码"],
            "prompt_tips": ["32GB 内存下保持页面文件可用", "显存不足时优先关闭其他模型进程"],
            "highlight": "本机已有 35B-A3B AD-IQ3_S（2 分片，约 29.8GB）",
        },
    },
    "faster-whisper-medium-local": {
        "family": "faster-whisper",
        "generation_characteristics": {
            "strengths": ["1.53GB 轻量高精度语音转写", "CPU/低显存即可运行"],
            "suitable_scenarios": ["字幕转写", "对白校对", "长音频 ASR"],
            "output_profile": {"outputs": ["带时间戳文本", "SRT"], "languages": ["多语言", "中文"]},
            "weaknesses": ["嘈杂/多人声需 VAD 分段", "实时性不如云端"],
            "recommended_tasks": ["语音转字幕", "对白对齐"],
            "prompt_tips": ["长音频分段并启用 VAD", "输出后人工校对专有名词"],
            "highlight": "字幕/转写主选，资源占用低",
        },
    },
    "indextts-2.5-local": {
        "family": "indextts",
        "generation_characteristics": {
            "strengths": ["本机配音主选，音色自然、情感表达好"],
            "suitable_scenarios": ["角色配音", "多角色对白", "旁白"],
            "output_profile": {"sample_rate": "48kHz", "delivery": "WAV + MP3 192kbps"},
            "weaknesses": ["参考音色质量影响输出", "长文本需按句分段"],
            "recommended_tasks": ["角色配音", "旁白", "对白合成"],
            "prompt_tips": ["提供干净参考音频", "按句生成并保留情绪标注"],
            "highlight": "本机配音主选",
        },
    },
    "cosyvoice3-0.5b-local": {
        "family": "cosyvoice",
        "generation_characteristics": {
            "strengths": ["5.05GB 轻量配音备选，速度快", "支持多音色"],
            "suitable_scenarios": ["快速配音", "备用音色", "旁白草稿"],
            "output_profile": {"sample_rate": "48kHz", "delivery": "WAV + MP3 192kbps"},
            "weaknesses": ["复杂情感与稳定性略逊 IndexTTS", "长句需分段"],
            "recommended_tasks": ["配音备选", "草稿配音"],
            "prompt_tips": ["短句分段合成后拼接"],
            "highlight": "轻量配音备选，IndexTTS 失败时回退",
        },
    },
}

BACKENDS = {
    "text": ["cuda", "rocm", "vulkan", "metal", "cpu"],
    "image": ["cuda", "rocm", "vulkan", "metal", "cpu"],
    "video": ["cuda"],
    "upscale": ["cuda", "rocm", "vulkan", "metal", "cpu"],
    "audio": ["cuda", "rocm", "metal", "cpu"],
    "3d": ["cuda"],
}


def make_profile(m: dict, core_ids: set[str], used_core: bool) -> dict:
    mid = m["id"]
    cat = m["category"]
    name = m.get("name") or mid
    tips = CATEGORY_TIPS[cat]
    cur: dict[str, Any] = CURATED.get(mid, {})
    size = round(float(m.get("size_gb") or 0.0), 2)
    quant = str(m.get("quant") or "未注明")
    desc = str(m.get("description") or "").strip() or f"{name}（{cat}）目录条目：{quant}"
    source_url = str(m.get("source_url") or "").strip()
    if not source_url:
        source_url = (
            "https://github.com/i-m-a-c-i-e/local-ai-hub-next/blob/main/src/local_ai_hub/lifecycle/data/model_catalog.json"
            if not used_core
            else "src/local_ai_hub/data/model_catalog.json"
        )
    gc = cur.get("generation_characteristics")
    if gc is None:
        gc = {
            "strengths": list(m.get("highlights") or [])[:3] or [desc[:80]],
            "suitable_scenarios": tips["scenarios"],
            "output_profile": {"format": tips["output"]},
            "weaknesses": list(m.get("weaknesses") or []) or tips["weaknesses"],
            "recommended_tasks": tips["tasks"],
            "prompt_tips": tips["tips"],
            "highlight": (list(m.get("highlights") or [None])[0] or f"{name}：{tips['strengths'][0]}"),
        }
    else:
        gc = dict(gc)
        if not gc.get("output_profile"):
            gc["output_profile"] = {"format": tips["output"]}
        if not gc.get("weaknesses"):
            gc["weaknesses"] = tips["weaknesses"]
        if not gc.get("recommended_tasks"):
            gc["recommended_tasks"] = tips["tasks"]
        if not gc.get("prompt_tips"):
            gc["prompt_tips"] = tips["tips"]
    gc.setdefault("suitable_scenarios", tips["scenarios"])
    gc.setdefault("strengths", [f"{name}：{tips['strengths'][0]}"])
    gc.setdefault("highlight", f"{name}：{gc['strengths'][0]}")
    resources = {
        "min_vram_gb": float(m.get("min_vram_gb") or 0.0),
        "recommended_vram_gb": float(m.get("recommended_vram_gb") or m.get("min_vram_gb") or 0.0),
        "min_ram_gb": float(m.get("min_ram_gb") or 8.0),
        "recommended_ram_gb": float(m.get("recommended_ram_gb") or m.get("min_ram_gb") or 16.0),
        "min_disk_gb": float(m.get("min_disk_gb") or max(8.0, round(size * 1.5, 1))),
        "runtime": str(m.get("runtime") or ("ollama" if cat == "text" else "comfyui")),
        "backends": list(BACKENDS.get(cat, ["cuda", "cpu"])),
        "supports_offload": bool(cat in {"text", "image", "upscale", "audio"}),
        "supports_disk_streaming": bool(cat in {"text", "image"} and size > 12.0),
        "requires_pagefile_gb": 0.0,
        "weights": {
            "total_gb": size,
            "quantization": quant,
            "components": list(cur.get("weights_components") or [{"name": name, "role": "weights", "size_gb": size}]),
        },
    }
    resources.update(cur.get("resources_override") or {})
    evidence = list(cur.get("evidence") or [])
    if not evidence:
        evidence = [
            {
                "source_type": "catalog",
                "source": (
                    "src/local_ai_hub/data/model_catalog.json"
                    if used_core
                    else "src/local_ai_hub/lifecycle/data/model_catalog.json"
                ),
                "measured_at": str(m.get("release") or "未注明"),
                "confidence": "medium",
                "hardware": {
                    "gpu": "通用桌面设备",
                    "vram_gb": resources["recommended_vram_gb"],
                    "ram_gb": resources["recommended_ram_gb"],
                    "backend": "cuda/cpu",
                    "os": "通用",
                },
                "recipe": quant,
                "metrics": {
                    "size_gb": size,
                    "quality_score": m.get("quality_score"),
                    "speed_score": m.get("speed_score"),
                },
                "quality_verdict": "目录评分与官方/社区公开参数整理，未标为本机实测",
            }
        ]
    profile = {
        "id": mid,
        "name": name,
        "aliases": [str(m.get("family"))] if m.get("family") and m.get("family") != mid else [],
        "category": cat,
        "family": str(cur.get("family") or m.get("family") or mid.split("-")[0]),
        "vendor": str(m.get("vendor") or "未注明"),
        "release": str(m.get("release") or "未注明"),
        "license": str(m.get("license") or "以模型卡为准（未独立核实）"),
        "source_url": source_url,
        "description": desc,
        "tags": list(m.get("tags") or []),
        "capabilities": list(m.get("capabilities") or []),
        "roles": (["standalone"] if used_core else ["lifecycle_catalog"]),
        "lifecycle_status": "active",
        "superseded_by": None,
        "generation_characteristics": gc,
        "resources": resources,
        "recipes": list(cur.get("recipes") or []),
        "evidence": evidence,
        "alternatives": [a for a in (cur.get("alternatives") or []) if a != mid],
        "not_recommended_when": list(
            cur.get("not_recommended_when")
            or ([] if cat not in {"video", "3d"} else ["显存低于 min_vram_gb 时不作为正常推荐"])
        ),
        "updated_at": UPDATED,
        "data_version": 1,
    }
    return profile


def main() -> None:
    core = json.loads(CORE.read_text(encoding="utf-8"))
    life = json.loads(LIFE.read_text(encoding="utf-8"))
    core_models = {m["id"]: m for m in core["models"]}
    life_models = {m["id"]: m for m in life["models"]}
    profiles = []
    used = set()
    for mid, m in core_models.items():
        profiles.append(make_profile(m, set(core_models), True))
        used.add(mid)
    for mid, m in life_models.items():
        if mid in used:
            continue
        profiles.append(make_profile(m, set(core_models), False))
        used.add(mid)
    by_cat: dict[str, list[str]] = {}
    for prof in profiles:
        by_cat.setdefault(prof["category"], []).append(prof["id"])
    for prof in profiles:
        if not prof.get("alternatives"):
            prof["alternatives"] = [i for i in by_cat.get(prof["category"], []) if i != prof["id"]][:2]
        if not prof.get("not_recommended_when"):
            res = prof["resources"]
            prof["not_recommended_when"] = [
                f"资源低于最低门槛（显存 {res['min_vram_gb']:g}GB / 内存 {res['min_ram_gb']:g}GB / 磁盘 {res['min_disk_gb']:g}GB）时不推荐",
                "后端不支持所需运行时（如 CUDA 专属配方）时降级到保守备选",
            ]
    payload = {
        "schema_version": 1,
        "version": 1,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updated_at": UPDATED,
        "source": "Generated from model_catalog.json + lifecycle/data/model_catalog.json + local measured facts (ai漫剧产线_环境清单.md / 3D模型A-B对比报告.html). Curated fields override generic catalog-derived text.",
        "sources": [
            {"id": "local-core-catalog", "path": "src/local_ai_hub/data/model_catalog.json", "kind": "catalog"},
            {
                "id": "local-lifecycle-catalog",
                "path": "src/local_ai_hub/lifecycle/data/model_catalog.json",
                "kind": "catalog",
            },
            {
                "id": "local-drama-env",
                "path": "ai漫剧产线_环境清单.md",
                "kind": "local_measurement",
                "measured_at": "2026-12-28",
            },
            {
                "id": "local-3d-ab",
                "path": "3D模型A-B对比报告.html",
                "kind": "local_measurement",
                "measured_at": "2026-12-28",
            },
        ],
        "profile_count": len(profiles),
        "categories": {
            c: sum(1 for p in profiles if p["category"] == c)
            for c in ["text", "image", "video", "upscale", "audio", "3d"]
        },
        "profiles": profiles,
    }
    canonical = json.dumps(
        {"schema_version": payload["schema_version"], "version": payload["version"], "profiles": profiles},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    payload["content_sha256"] = hashlib.sha256(canonical).hexdigest()
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, len(profiles), payload["categories"], payload["content_sha256"])


if __name__ == "__main__":
    main()
