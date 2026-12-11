from dataclasses import dataclass, asdict

ERROR, WARN, INFO = "ERROR", "WARN", "INFO"
ORDER = {ERROR: 0, WARN: 1, INFO: 2}


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    file: str = ""
    line: int = 0
    fix: str = ""
    snippet: str = ""
    listing: list = None   # [[heading, [[first line, last line, code, reason], ...]], ...]: grouped blocks, shown as lists

    def __post_init__(self):
        if self.listing is None:
            self.listing = []

    def dict(self):
        return {k: v for k, v in asdict(self).items() if v not in ("", 0, [])}
