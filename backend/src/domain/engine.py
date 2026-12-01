from sqlalchemy import Engine

from . import ledger
from .inputs import Lookup, Payload, Stock
from .invariant import measure
from .search import entries, search
from .tree import Node, retire, stock


def compute(payload: Payload, db: Engine) -> dict:
    root = Node("")
    trail = []
    split_count = 0
    merge_count = 0
    with db.begin() as connection, ledger.reference(connection):
        for step, action in enumerate(payload.actions, start=1):
            report = {"step": step, "action": action.action}
            if isinstance(action, Lookup):
                total, rows, edges = search(root, action.prefix, action.limit)
                if (total, rows) != ledger.lookup(connection, action.prefix, action.limit):
                    raise RuntimeError("前缀结果与 MySQL 不一致")
                report.update(prefix=action.prefix, total=total, samples=rows,
                              truncated=total > len(rows), edges_examined=edges)
            elif isinstance(action, Stock):
                status, splits = stock(root, action.sample.code, action.sample)
                if status != ledger.put(connection, action.sample):
                    raise RuntimeError("入架结果与 MySQL 不一致")
                split_count += splits
                report.update(code=action.sample.code, status=status, edge_splits=splits)
            else:
                status, merges = retire(root, action.code)
                if status != ledger.remove(connection, action.code):
                    raise RuntimeError("退架结果与 MySQL 不一致")
                merge_count += merges
                report.update(code=action.code, status=status, edge_merges=merges)
            report["index"] = measure(root)
            trail.append(report)
        inventory = [sample.model_dump() for sample in entries(root)]
        if inventory != ledger.snapshot(connection):
            raise RuntimeError("最终库存与 MySQL 不一致")
    return {"trail": trail, "stock": inventory, "edge_splits": split_count,
            "edge_merges": merge_count, "matches_mysql": True}
