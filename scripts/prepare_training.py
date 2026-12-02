# 第8阶段实现；对应讲解见 doc/08 阶段教程。
import argparse
import json
from pathlib import Path

from training.contracts import prepare

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.source, args.output), ensure_ascii=False, indent=2))
