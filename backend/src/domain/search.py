from itertools import islice

from .tree import Node


def entries(node: Node):
    if node.sample is not None:
        yield node.sample
    for branch in sorted(node.children):
        yield from entries(node.children[branch])


def search(root: Node, prefix: str, limit: int) -> tuple[int, list[dict], int]:
    node = root
    edges = 0
    while prefix:
        child = node.children.get(prefix[0])
        if child is None:
            return 0, [], edges
        edges += 1
        if child.label.startswith(prefix):
            node = child
            break
        if not prefix.startswith(child.label):
            return 0, [], edges
        node = child
        prefix = prefix[len(child.label):]
    return node.count, [sample.model_dump() for sample in islice(entries(node), limit)], edges
