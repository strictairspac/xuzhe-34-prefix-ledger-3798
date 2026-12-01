from dataclasses import dataclass, field

from .inputs import Sample


@dataclass
class Node:
    label: str
    sample: Sample | None = None
    children: dict[str, "Node"] = field(default_factory=dict)
    count: int = 0

    def refresh(self) -> None:
        self.count = int(self.sample is not None) + sum(child.count for child in self.children.values())


def common_length(left: str, right: str) -> int:
    for index, (a, b) in enumerate(zip(left, right)):
        if a != b:
            return index
    return min(len(left), len(right))


def stock(node: Node, suffix: str, sample: Sample) -> tuple[str, int]:
    if not suffix:
        status = "already_stocked" if node.sample else "stocked"
        if node.sample is None:
            node.sample = sample
        node.refresh()
        return status, 0

    branch = suffix[0]
    child = node.children.get(branch)
    if child is None:
        node.children[branch] = Node(suffix, sample, count=1)
        node.refresh()
        return "stocked", 0
    length = common_length(suffix, child.label)
    if length == len(child.label):
        status, splits = stock(child, suffix[length:], sample)
    else:
        middle = Node(child.label[:length])
        child.label = child.label[length:]
        middle.children[child.label[0]] = child
        node.children[branch] = middle
        status, splits = stock(middle, suffix[length:], sample)
        splits += 1
    node.refresh()
    return status, splits


def retire(node: Node, suffix: str) -> tuple[str, int]:
    if not suffix:
        if node.sample is None:
            return "not_found", 0
        node.sample = None
        node.refresh()
        return "retired", 0

    branch = suffix[0]
    child = node.children.get(branch)
    if child is None or not suffix.startswith(child.label):
        return "not_found", 0
    status, merges = retire(child, suffix[len(child.label):])
    if status == "not_found":
        return status, merges
    if not child.count:
        del node.children[branch]
    elif child.sample is None and len(child.children) == 1:
        successor, = child.children.values()
        successor.label = child.label + successor.label
        node.children[branch] = successor
        merges += 1
    node.refresh()
    return status, merges
