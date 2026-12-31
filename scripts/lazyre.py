"""Patterns compiled on first use. The hooks start a new process on every tool call and most calls
need only a few of the patterns, so compiling all of them at import was most of the start-up time."""
import re


class Rx:
    __slots__ = ("args", "rx")

    def __init__(self, pattern, flags=0):
        self.args, self.rx = (pattern, flags), None

    def __getattr__(self, name):              # search, match, sub, finditer, split, pattern, ...
        if self.rx is None:
            self.rx = re.compile(*self.args)
        return getattr(self.rx, name)


def rx(pattern, flags=0):
    return Rx(pattern, flags)
