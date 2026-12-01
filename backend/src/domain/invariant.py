from .tree import Node


def measure(root: Node) -> dict:
    def inspect(node: Node, path: str, root_node: bool) -> tuple[int, int, int]:
        if root_node and (node.label or node.sample):
            raise RuntimeError("根节点包含代号")
        if not root_node and (not node.label or (not node.sample and len(node.children) < 2)):
            raise RuntimeError("存在空节点或未压缩分支")
        if node.sample and node.sample.code != path:
            raise RuntimeError("到达路径与试样代号不一致")

        word_count = int(node.sample is not None)
        nodes = 1
        edge_chars = len(node.label)
        for branch, child in node.children.items():
            if not child.label.startswith(branch):
                raise RuntimeError("子边前导字符不一致")
            subwords, subnodes, chars = inspect(child, path + child.label, False)
            word_count += subwords
            nodes += subnodes
            edge_chars += chars
        if word_count != node.count:
            raise RuntimeError("缓存的子树计数不一致")
        return word_count, nodes, edge_chars

    stock_count, nodes, edge_characters = inspect(root, "", True)
    return {"stock_count": stock_count, "nodes": nodes, "edge_characters": edge_characters}
