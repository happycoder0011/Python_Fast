"""Targeted workload: recursive binary-tree construction and traversal."""

DEFAULT_N = 16


class Node:
    __slots__ = ("val", "left", "right")

    def __init__(self, val, left=None, right=None):
        self.val = val
        self.left = left
        self.right = right


def build(depth, val):
    if depth == 0:
        return Node(val)
    return Node(val, build(depth - 1, val * 2), build(depth - 1, val * 2 + 1))


def check(node):
    if node.left is None:
        return node.val & 255
    return (node.val + check(node.left) - check(node.right)) & 0xFFFF


def prepare(n):
    return n


def run(n):
    total = 0
    for k in range(3):
        tree = build(n, k + 1)
        total += check(tree)
    return total


def verify(result, n):
    assert isinstance(result, int) and result >= 0
