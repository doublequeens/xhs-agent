"""Reproduce the three independent live regressions; no publication side effects."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

TASK92_BRIEF = (
    "封面完整表达下班临时有约，约5分钟从工作妆调整到约会妆，避免硬性时效承诺、截断或重复。"
    "③按压恢复和④重点转移各与自己的说明同组。最后给独立、从①到⑤顺读可截图的核对清单。"
    "保留二十秒定位、两三处、可跳过定妆和按肤质/情况调整等限定。使用提供的正式无字插画作局部配图。"
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--art", type=Path, required=True)
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument(
        "--case", choices=["task92", "sparse", "dense"], action="append"
    )
    args = parser.parse_args()

    def one(case):
        out = args.out / case
        out.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            "-m",
            "src.editorial.cli",
            "--article",
            str(Path(__file__).parent / case / "article.txt"),
            "--out",
            str(out),
        ]
        if args.env_file:
            cmd += ["--env-file", str(args.env_file)]
        if case == "task92":
            cmd += [
                "--brief",
                TASK92_BRIEF,
                "--asset",
                "commute=" + str(args.art),
                "--compare",
                str(args.old),
            ]
        if case == "sparse":
            cmd += ["--scale", "2"]
        with (out / "run.log").open("a") as log:
            rc = subprocess.call(cmd, stdout=log, stderr=subprocess.STDOUT)
        print(case, rc, out / "index.html", flush=True)
        return rc

    with ThreadPoolExecutor(max_workers=3) as pool:
        return max(pool.map(one, args.case or ["task92", "sparse", "dense"]))


if __name__ == "__main__":
    sys.exit(main())
