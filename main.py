"""Entry point: run both strategies and print the comparison report.

Usage:
    python main.py
"""

from simulate import run_comparison


def main() -> None:
    print(run_comparison())


if __name__ == "__main__":
    main()
