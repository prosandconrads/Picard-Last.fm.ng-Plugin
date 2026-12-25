import fnmatch
import re


def _normalize(value):
    return ' '.join(value.lower().split())


def _has_wildcard(pattern):
    return '*' in pattern or '?' in pattern


class ListSearchlist:
    """
    Create a list-like tag checker from an iterable of strings.
    Strings can be in any case, whitespace is normalized, and glob wildcards
    (``*`` and ``?``) are supported in both include and exclude lists.
    """
    def __init__(self, include=None, exclude=None):
        self.include = set()
        self.include_patterns = []
        self.exclude = set()
        self.exclude_patterns = []

        for value in (include or []):
            self.add_include(value)
        for value in (exclude or []):
            self.add_exclude(value)

    def add_include(self, name):
        """
        Add a single tag name or wildcard pattern to the include list.
        """
        norm = _normalize(name)
        if not norm:
            return
        if _has_wildcard(norm):
            self.include_patterns.append(re.compile(fnmatch.translate(norm)))
        else:
            self.include.add(norm)

    def add_exclude(self, name):
        """
        Add a single tag name or wildcard pattern to the exclude list.
        """
        norm = _normalize(name)
        if not norm:
            return
        if _has_wildcard(norm):
            self.exclude_patterns.append(re.compile(fnmatch.translate(norm)))
        else:
            self.exclude.add(norm)

    def is_excluded(self, value):
        norm = _normalize(value)
        if norm in self.exclude:
            return True
        return any(pattern.match(norm) for pattern in self.exclude_patterns)

    def match(self, value):
        """
        Return True if the value is found in the include set or matches an
        include wildcard pattern. Override to change the matching.
        """
        norm = _normalize(value)
        if norm in self.include:
            return True
        return any(pattern.match(norm) for pattern in self.include_patterns)

    def __contains__(self, value):
        """
        Return True if the value is matched and not excluded, False otherwise.
        """
        if not isinstance(value, str):
            return False
        if self.is_excluded(value):
            return False
        return bool(self.match(value))

    def __repr__(self):
        return '<{}([{}, ...])>'.format(
            self.__class__.__name__,
            ', '.join(sorted(self.include)[:3])
        )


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
        if self.regexp.match(value.strip()):
            return True
        # single tags added on top of the pattern
        return super().match(value)

    def __repr__(self):
        return "<{}('{}')>".format(
            self.__class__.__name__,
            self.regexp.pattern
        )
