"""Agent registry: provider name -> implementation."""

from .base import Agent, AgentSettings


def make_agent(settings: AgentSettings) -> Agent:
    if settings.provider == "anthropic":
        from .anthropic_agent import AnthropicAgent
        return AnthropicAgent(settings)
    if settings.provider == "ollama":
        from .ollama_agent import OllamaAgent
        return OllamaAgent(settings)
    if settings.provider == "scripted":
        from .scripted import SkillFollowingAgent
        return SkillFollowingAgent(settings)
    raise ValueError(f"unknown provider: {settings.provider}")
