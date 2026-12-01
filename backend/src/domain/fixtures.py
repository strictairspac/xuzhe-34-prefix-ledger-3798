SAMPLE = {
    "actions": [
        {"action": "stock", "sample": {"code": "MUSK", "bin_slot": "R-02", "grams": 20}},
        {"action": "stock", "sample": {"code": "MUSK-BETA", "bin_slot": "R-04", "grams": 13}},
        {"action": "stock", "sample": {"code": "MUSK-BASE", "bin_slot": "R-05", "grams": 28}},
        {"action": "stock", "sample": {"code": "MUSK_BASE", "bin_slot": "R-09", "grams": 12}},
        {"action": "lookup", "prefix": "MU", "limit": 2},
        {"action": "lookup", "prefix": "MUSK-B", "limit": 10},
        {"action": "lookup", "prefix": "MUSK_", "limit": 10},
        {"action": "retire", "code": "MUSK-BETA"},
        {"action": "lookup", "prefix": "MUSK-BA", "limit": 10},
        {"action": "retire", "code": "MUSK-BETA"},
        {"action": "stock", "sample": {"code": "MUSK", "bin_slot": "R-99", "grams": 15}},
        {"action": "lookup", "prefix": "MUSK", "limit": 10},
    ],
}
