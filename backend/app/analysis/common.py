from __future__ import annotations

import re
from dataclasses import dataclass

# Variable names that suggest a credential.
SECRET_KEY_PATTERN = re.compile(r"(KEY|SECRET|PASSWORD|PASSWD|TOKEN|CREDENTIAL)", re.IGNORECASE)


@dataclass
class Finding:
    rule_id: str
    severity: str
    file: str
    line: int | None
    message: str
    remediation: str
