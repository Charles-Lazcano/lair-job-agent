"""Location / category / title filters and kind classification, driven by settings.yaml."""
from __future__ import annotations

import re

from .config import settings


class Filters:
    def __init__(self, cfg: dict | None = None):
        f = (cfg or settings()).get("filters", {})
        comp = lambda xs: [re.compile(x, re.I) for x in xs or []]
        self.locations = comp(f.get("locations"))
        self.exclude_locations = comp(f.get("exclude_locations"))
        self.categories = {c.lower() for c in f.get("categories") or []}
        self.exclude = comp(f.get("exclude_titles"))
        self.include = comp(f.get("include_titles"))
        self.intern = comp(f.get("intern_titles"))

    def location_ok(self, locations: list[str] | str) -> bool:
        if isinstance(locations, str):
            locations = re.split(r";|\s\|\s|</?br\s*/?>", locations)
        # keep the job if ANY of its locations is in an allowed area and not an excluded one
        # (so "Oakland, CA; Austin, TX" stays because of Austin, while "Oakland, CA" alone is dropped)
        for loc in locations:
            loc = loc.strip()
            if any(p.search(loc) for p in self.exclude_locations):
                continue
            if any(p.search(loc) for p in self.locations):
                return True
        return False

    def category_ok(self, category: str | None) -> bool:
        return category is None or category.lower() in self.categories

    def title_ok(self, title: str) -> bool:
        return not any(p.search(title) for p in self.exclude)

    def include_ok(self, title: str) -> bool:
        """For lists without categories: the title must look like a software / AI / ML / data role."""
        return not self.include or any(p.search(title) for p in self.include)

    def kind(self, title: str, default: str = "newgrad") -> str:
        if any(p.search(title) for p in self.intern):
            return "intern"
        return default

    def keep(self, title: str, locations, category: str | None = None) -> bool:
        return self.title_ok(title) and self.category_ok(category) and self.location_ok(locations)
