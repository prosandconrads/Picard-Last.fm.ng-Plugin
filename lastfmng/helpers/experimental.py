class SearchTree(dict):
    def __init__(self, trunk, branches):
        self.trunk = trunk
        normalized = {k.lower(): v for k, v in branches.items()}
        super().__init__(normalized)

    def get_searchlist(self, result):
        try:
            toptags = result.get(self.trunk)
            toptag_name = toptags[0][0].lower()
            return self.get(toptag_name)
        except (TypeError, IndexError, AttributeError):
            return None
