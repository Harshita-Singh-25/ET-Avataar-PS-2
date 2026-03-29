"""
orchestrix/tools/base.py
ToolResult + tool registry singleton pattern.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class ToolResult:
    success: bool
    data: Any
    error: Optional[str] = None
    status_code: int = 200
    # Parsed response body (set by tool on failure so retry.py can classify semantically)
    response_body: Optional[Dict] = field(default=None, repr=False)

    def __bool__(self) -> bool:
        return self.success