"""
Script functions
----------------

This module contains additional script functions required by or recommended
to be used with the plugin.

Script functions need to be registered in __init__.py!
"""


def func_set2(parser, name, value):
    """Adds ``value`` to the variable ``name``."""
    if value:
        if name.startswith('_'):
            name = '~' + name[1:]
        if hasattr(parser.context, 'getall'):
            values = list(parser.context.getall(name))
        else:
            existing = parser.context.get(name, '')
            if isinstance(existing, list):
                values = list(existing)
            else:
                values = [v.strip() for v in existing.split(';') if v.strip()]
        if value not in values:
            values.append(value)
        parser.context[name] = values
    return ''
