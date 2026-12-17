"""nvidia-smi CSV output parsing."""

from __future__ import annotations

from local_ai_hub.hardware import parse_nvidia_smi


def test_8gb_laptop_vram_snaps_to_8_0() -> None:
    # 8151 MiB on an "8 GB" laptop GPU must normalize to the marketed 8.0 GB class.
    output = "0, NVIDIA GeForce RTX 5060 Laptop GPU, 8151, 7000, 1151, 572.83, 55, 12"
    gpus = parse_nvidia_smi(output)
    assert len(gpus) == 1
    gpu = gpus[0]
    assert gpu["name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert gpu["vram_total_gb"] == 8.0
    assert gpu["vram_free_gb"] == round(7000 / 1024.0, 2)
    assert gpu["vram_used_gb"] == round(1151 / 1024.0, 2)
    assert gpu["driver_version"] == "572.83"
    assert gpu["temperature_c"] == 55.0
    assert gpu["utilization_percent"] == 12.0
    assert gpu["source"] == "nvidia-smi"


def test_16gb_card_parses_full() -> None:
    output = "0, NVIDIA GeForce RTX 5090, 16384, 14000, 2384, 576.02, 60, 30"
    gpus = parse_nvidia_smi(output)
    assert gpus[0]["vram_total_gb"] == 16.0


def test_empty_and_bad_lines_skipped() -> None:
    assert parse_nvidia_smi("") == []
    assert parse_nvidia_smi("garbage line\n0, only-three, 1024") == []
    # Unknown total is dropped.
    gpus = parse_nvidia_smi("0, Mystery GPU, N/A, 500, 100, 572.83")
    assert gpus == []


def test_multiple_gpus_indexed() -> None:
    output = (
        "0, First GPU, 8151, 7000, 1151, 572.83, 55, 12\n"
        "1, Second GPU, 8151, 6500, 1651, 572.83, 58, 18"
    )
    gpus = parse_nvidia_smi(output)
    assert [g["index"] for g in gpus] == [0, 1]
    assert all(g["vram_total_gb"] == 8.0 for g in gpus)
