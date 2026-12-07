"""Example code listed by the example test run. It was never run."""
import argparse

parser = argparse.ArgumentParser()
parser.add_argument("--controller", default="tuned")
parser.add_argument("--episodes", type=int, default=25000)
parser.add_argument("--seed", type=int, default=0)
parser.add_argument("--measure", default="success")
print(parser.parse_args())
