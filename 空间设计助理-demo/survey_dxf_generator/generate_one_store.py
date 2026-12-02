#!/usr/bin/env python3
"""Generate and validate exactly one store survey DXF set."""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from generate_store_surveys import default_config, load_config, make_shop, write_shop
from validate_store_surveys import validate_dataset


def main() -> int:
    parser = argparse.ArgumentParser(description="生成并校验一组门店平面与立面测绘 DXF")
    parser.add_argument("--output", type=Path, default=Path("output_one"), help="输出目录")
    parser.add_argument("--shape", choices=["矩形", "正方形", "L型", "T型", "凹字形(U型)", "多边形", "不规则形"], default="矩形", help="门店轮廓类型")
    parser.add_argument("--seed", type=int, default=20261023, help="随机种子，便于复现")
    args = parser.parse_args()

    cfg = default_config()
    cfg["count"] = 1
    cfg["seed"] = args.seed
    cfg["shape_cycle"] = [args.shape]
    rng = random.Random(args.seed)
    args.output.mkdir(parents=True, exist_ok=True)
    shop = make_shop(1, args.shape, rng, cfg)
    metadata = write_shop(shop, args.output / "store_001")
    sample = {"shop": shop, "metadata": metadata, "directory": args.output / "store_001"}
    report = validate_dataset([sample], args.output)
    print(f"已生成 1 组：{(args.output / 'store_001').resolve()}")
    print(f"形状：{args.shape}；校验：{report['passed']}/{report['total']} 组通过")
    print(f"校验报告：{(args.output / 'validation_report.md').resolve()}")
    return 0 if report["passed"] == report["total"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
