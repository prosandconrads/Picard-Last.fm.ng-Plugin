import re


def _normalize(value):
    return ' '.join(value.lower().split())


class ListSearchlist:
    """
    Create a list-like tag checker from an iterable of strings.
    Strings can be in any case and whitespace is normalized.
    """
    def __init__(self, include=None, exclude=None):
        self.include = {
            _normalize(value) for value in (include or []) if _normalize(value)
        }
        self.exclude = {
            _normalize(value) for value in (exclude or []) if _normalize(value)
        }

    def match(self, value):
        """
        Return True if the value is found in the include set of tag names.
        Override to change the matching.
        """
        return _normalize(value) in self.include

    def __contains__(self, value):
        """
        Return True if the value is found in the include set of tag names,
        and False if the value is in the exclude set or not in include.
        """
        if not isinstance(value, str):
            return False
        if _normalize(value) in self.exclude:
            return False
        return bool(self.match(value))

    def __repr__(self):
        return '<{}([{}, ...])>'.format(
            self.__class__.__name__,
            ', '.join(sorted(self.include)[:3])
        )

    def add_exclude(self, name):
        """
        Add a single tag name to the exclude set.
        """
        norm = _normalize(name)
        if norm:
            self.exclude.add(norm)


class StringSearchlist(ListSearchlist):
    """
    Create a list-like tag checker from a string with a certain separator.
    """
    def __init__(self, string, separator=','):
        super().__init__(string.split(separator))


class RegexpSearchlist(ListSearchlist):
    """
    Use a regular expression to check tags for validity instead of a list
    with the same interface (the `in` operator).
    """
    def __init__(self, regexp):
        super().__init__(None)
        self.regexp = re.compile(regexp)

    def match(self, value):
        return bool(self.regexp.match(value.strip()))

    def __repr__(self):
        return "<{}('{}')>".format(
            self.__class__.__name__,
            self.regexp.pattern
        )
