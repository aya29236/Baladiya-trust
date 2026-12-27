"""Base contract for modular Baladiya-Trust Agent Skills."""

from abc import ABC, abstractmethod


class BaseAgentSkill(ABC):
    """Abstract base class for reusable, unit-tested Baladiya-Trust Agent Skills."""

    skill_name: str = "BaseAgentSkill"
    version: str = "1.0.0"

    @abstractmethod
    def execute(self, *args, **kwargs):
        """Run the deterministic skill logic and return a structured dictionary."""
