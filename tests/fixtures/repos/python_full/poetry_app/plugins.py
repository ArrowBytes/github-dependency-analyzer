import importlib


def load(name):
    client = importlib.import_module("httpx")
    return client, importlib.import_module(name)
