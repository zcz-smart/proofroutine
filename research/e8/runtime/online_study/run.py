import json

def packed(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))

def require(condition, message):
    if not condition:
        raise ValueError(message)
